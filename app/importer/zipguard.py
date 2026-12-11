# app/importer/zipguard.py
"""导入包守卫（票 002 / 规格 US-02）：把用户上传的 zip 安全地铺成一棵目录树。

两类处置，共同不变式是**都不静默丢弃**：

- **拒收整包**（安全）：绝对路径、`..` 段、盘符、符号链接条目、体积或数量超限。
  这类东西一旦落地就是事故，不是噪声。
- **跳过并在报告里列名**（产物、凭据、平台保留名）：`IGNORE_DIRS` 及常见构建输出、`.env` 与私钥、
  顶层 `app.json` / `deploy/` / `releases/`。
  跳过而不拒收的理由：没人会为导入去清理 `node_modules`，也没人该为项目里有个 `deploy/` 而改名；
  但 `.env` 与保留名必须**报出来**，否则交付的是一个连不上库、且不知道为什么连不上库的应用。
"""
from __future__ import annotations

import re
import shutil
import stat
import zipfile
from pathlib import Path

from app.deploy.errors import DeployError
from app.workspace_ignore import IGNORE_DIRS

# 限额是**默认值**，用例与部署端都可下调；函数内按模块属性读，monkeypatch 才生效。
# 解压后总量必须显著高于 probe.MAX_ZIP_BYTES（1GB）：低于它，「允许 1GB 的包」就是一句空话，
# 合法包永远死在解压闸上；同时它仍是 zip 炸弹的有效闸门（相对压缩包约 3 倍余量）。
MAX_TOTAL_BYTES = 3 * 1024 * 1024 * 1024  # 解压后总量
MAX_SINGLE_BYTES = 200 * 1024 * 1024      # 单文件
MAX_FILE_COUNT = 20000                    # 文件条目数


def fmt_cap(n: int) -> str:
    """上限的给人看写法：整 GB 报 GB（1GB 比 1024MB 好读），其余按 MB。"""
    if n >= 1024 ** 3 and n % (1024 ** 3) == 0:
        return f"{n // (1024 ** 3)}GB"
    return f"{n // (1024 * 1024)}MB"


# 与文件树、Agent 检索共用 IGNORE_DIRS 那一份名单，这里只补导入特有、且明显是产物的目录。
# 另抄一份的代价是老毛病：文件树看得见、导入却丢了，或反过来。
ARTIFACT_DIRS = set(IGNORE_DIRS) | {
    "target", ".idea", ".vscode", ".next", ".nuxt", "coverage",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".nyc_output", "__MACOSX",
}
SECRET_NAMES = {".npmrc", ".netrc", ".htpasswd", ".env"}
SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks")
SECRET_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
# 平台自己占用的名字：项目的这份不落地（落地就是覆盖平台件），但必须报告。
# `app.json` 是平台清单的落点、`deploy/` 是平台生成的 compose 与 .env 所在——
# 外部项目里有这两个并不罕见，拒收整包等于把改名成本推给用户。
RESERVED_TOP = {"deploy", "app.json", "releases"}
# `.env.example` 是给人看的模板：当凭据丢掉会让用户根本不知道该往清单里填什么键。
ENV_TEMPLATE_STEMS = {"example", "sample", "template", "dist"}

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _parts(name: str) -> list[str]:
    return [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]


def _reject_reason(name: str) -> str | None:
    """条目名是否必须拒收（返回原因）。判据只看名字，不碰文件系统。

    盘符那条不是可有可无：Windows 上 `Path(dest) / "C:/x"` 会**整段替换**目标而不是拼在后面，
    字符串判据放过去之后只有 resolve() 拦得住（ADR-0051 的终审同款缺口）。所以这里先按名字拒，
    落盘前再复核一次路径归属。
    """
    posix = name.replace("\\", "/")
    if posix.startswith("/"):
        return "绝对路径"
    if _DRIVE_RE.match(posix):
        return "Windows 绝对路径（盘符开头）"
    parts = _parts(name)
    if any(p == ".." for p in parts):
        return "路径穿越（含 .. 段）"
    return None


def _is_reserved(parts: list[str]) -> bool:
    """顶层是否撞上平台保留名（`app.json` / `deploy/` / `releases/`）。"""
    return bool(parts) and parts[0] in RESERVED_TOP


def _is_artifact(parts: list[str], is_dir: bool) -> bool:
    """目录段命中产物名单才算：一个叫 `build` 的**文件**（shell 脚本）不该被藏掉。"""
    names = parts if is_dir else parts[:-1]
    return any(p in ARTIFACT_DIRS for p in names)


def _is_secret(name_part: str) -> bool:
    if name_part in SECRET_NAMES or name_part.endswith(SECRET_SUFFIXES):
        return True
    if name_part.startswith(SECRET_PREFIXES):
        return True
    if name_part.startswith(".env."):
        return name_part[len(".env."):] not in ENV_TEMPLATE_STEMS
    return False


def _safe_target(dest: Path, parts: list[str]) -> Path:
    target = dest
    for p in parts:
        target = target / p
    resolved = target.resolve()
    root = dest.resolve()
    if resolved != root and root not in resolved.parents:
        raise DeployError(f"导入包条目落点越出目标目录：{'/'.join(parts)}")
    return target


def single_root_prefix(src) -> str:
    """顶层只有一个目录时返回带斜杠的目录名（如 `hdmx/`），否则返回空串。

    Windows「发送到压缩文件夹」与 GitHub 下载的 zip 都把工程包在一层同名目录里。
    解压前剥掉它，保留名（`app.json` / `deploy/` / `releases/`）的判定就仍作用在**工程根**上——
    包裹层里夹带的同名内容不剥，会直接落在平台生成的根上并把平台文件覆盖掉。
    根上只要散落一个文件（README、.DS_Store）就不剥：那说明包本身就是工程根。
    """
    try:
        with zipfile.ZipFile(src) as z:
            names = [n.replace("\\", "/") for n in z.namelist()]
    except (zipfile.BadZipFile, OSError):
        return ""
    first = ""
    for name in names:
        parts = _parts(name)
        if not parts:
            continue
        if parts[0] in ARTIFACT_DIRS:
            continue                      # __MACOSX 这类反正会被跳过，不参与包裹判定
        if len(parts) == 1 and not name.endswith("/"):
            return ""                     # 根上有散文件：包本身就是工程根
        if not first:
            first = parts[0]
        elif parts[0] != first:
            return ""
    return f"{first}/" if first else ""


def _strip(name: str, prefix: str) -> str | None:
    """按包裹层剥掉条目名；包裹目录条目本身返回 None（不落地）。"""
    if not prefix:
        return name
    posix = name.replace("\\", "/")
    if posix in (prefix, prefix.rstrip("/")):
        return None
    if posix.startswith(prefix):
        return posix[len(prefix):]
    return name                           # 同源计算不该走到这；保守按原名处理


def extract(src, dest_dir, *, strip_prefix: str = "") -> dict:
    """把 zip 铺到 dest_dir，返回 `{files, bytes, skipped}`。

    `src` 可以是路径或已打开的可读对象（端点传临时文件对象，测试传 BytesIO）。
    `strip_prefix` 由 `single_root_prefix` 算出：只剥包裹层，其余判定（保留名/产物/凭据）
    都以剥后的工程根为准。
    拒收时把本函数创建的目录清掉——半途留下的残树会让「修好再传一次」看到脏状态。
    """
    dest = Path(dest_dir)
    created = not dest.exists()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        return _extract_into(src, dest, strip_prefix)
    except Exception:
        if created:
            shutil.rmtree(dest, ignore_errors=True)
        raise


def _extract_into(src, dest: Path, strip_prefix: str = "") -> dict:
    skipped: list[dict] = []
    total = files = 0
    with zipfile.ZipFile(src) as z:
        for info in z.infolist():
            name = _strip(info.filename, strip_prefix)
            if name is None:
                continue
            reason = _reject_reason(name)
            if reason:
                raise DeployError(f"导入包含有不能落盘的条目：{name}（{reason}）")
            if stat.S_ISLNK(info.external_attr >> 16):
                # 符号链接可以指向工作区外，也可以把平台文件递进应用镜像里——一律拒收。
                raise DeployError(f"导入包含符号链接条目：{name}（不支持，请改为真实文件）")
            parts = _parts(name)
            if not parts:
                continue
            is_dir = name.replace("\\", "/").endswith("/")
            if _is_artifact(parts, is_dir):
                skipped.append({"path": name, "kind": "artifact",
                                "reason": "构建产物目录，不需要导入（平台会自己装依赖）"})
                continue
            if _is_reserved(parts):
                skipped.append({"path": name, "kind": "reserved",
                                "reason": "平台保留名未导入（app.json 与 deploy/ 由平台生成）；"
                                          "要保留这份内容请改名后重新导入"})
                continue
            if is_dir:
                _safe_target(dest, parts).mkdir(parents=True, exist_ok=True)
                continue
            if _is_secret(parts[-1]):
                skipped.append({"path": name, "kind": "secret",
                                "reason": "疑似凭据文件未导入；请在导入清单的环境变量里填写真实值"})
                continue
            if info.file_size > MAX_SINGLE_BYTES:
                raise DeployError(f"导入包内单个文件过大：{name}"
                                  f"（超过 {fmt_cap(MAX_SINGLE_BYTES)}）")
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise DeployError(f"导入包解压后体积超过上限"
                                  f"（{fmt_cap(MAX_TOTAL_BYTES)}）")
            if files + 1 > MAX_FILE_COUNT:
                raise DeployError(f"导入包文件数量超过上限（{MAX_FILE_COUNT} 个）")
            target = _safe_target(dest, parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with z.open(info) as fin, target.open("wb") as fout:
                while chunk := fin.read(1 << 20):
                    written += len(chunk)
                    # 头部声明可以撒谎：实际写字节再兜一道，越线即停。
                    if written > MAX_SINGLE_BYTES:
                        raise DeployError(f"导入包内单个文件实际体积超过上限：{name}")
                    fout.write(chunk)
            files += 1
            total += max(written - info.file_size, 0)
    return {"files": files, "bytes": total, "skipped": skipped}
