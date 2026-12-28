"""测试账本（规格 2026-12-24，ADR-0098）：每次测试档运行留一行可查的账。

写入是**旁路**：落库失败绝不影响 `run_check` 的返回（纪律同 `tool_metric_service`）——账本出事
不该把一次已经跑完的自检变成错误。判定域只有两个测试档：`backend_test` / `frontend_test`；
编译与类型检查不进账，否则「编译过」会在卡片上冒充「测试通过」。

过期判定靠**运行时源码指纹**：一次通过的账只给它当时那份代码作证，代码又变了就必须重跑。
"""
import asyncio
import hashlib
import logging
import os
from pathlib import Path

from sqlalchemy import text

from app.deploy.manifest import IMPORTED_STACK

logger = logging.getLogger(__name__)

TEST_PRESETS = ("backend_test", "frontend_test")
ARM_BY_PRESET = {"backend_test": "backend", "frontend_test": "frontend"}
_EMPTY_ARM = {"passed": None, "exit_code": None, "tested_at": None, "stale": False}

# 受测面只有这两棵树：`deploy/` 由平台渲染、README 不参与运行，改动不该让徽章过期；
# 反过来 node_modules / 构建产物变了也不代表用户改了代码。
_FP_TREES = ("backend", "frontend")
_FP_SKIP_DIRS = {"node_modules", "target", "dist", "build", "__pycache__", "venv",
                 "coverage", "htmlcov"}
# 隐藏目录一律排除（`.git`/`.venv`/`.idea`/`.pytest_cache`/`.mypy_cache`/`.vite`/`.cache`…）：
# 真容器验收抓到 `backend_test` 跑完在挂载的 `backend/` 里留下 `.pytest_cache`，
# 被算进指纹后会让**另一臂**刚落的账立刻假过期——自检自己弄脏了自己的靶。
_FP_SKIP_SUFFIX = {".pyc", ".pyo", ".tsbuildinfo", ".log"}
_FP_SKIP_NAMES = {".coverage", "coverage.xml", "junit.xml", ".eslintcache"}
# 缓存按**树签名**判等（文件数 + 总字节 + 最新 mtime + 路径集），不靠时间窗：
# 卡片 5s 轮询时工程通常没动，签名一致就直接复用哈希；一旦动过立刻重算，
# 不会出现「改了代码但 10 秒内徽章还说没过期」那种假新鲜。
_fp_cache: dict[str, tuple[tuple, str]] = {}

_INSERT = text(
    "INSERT INTO app_test_result (app_id, preset, passed, exit_code, duration_seconds, "
    "fingerprint, output_tail) VALUES (:app, :preset, :passed, :code, :secs, :fp, :tail)")

# DISTINCT ON 取每 (应用, 档位) 的最近一次；tested_at 同值时按 id 兜底，保证两次运行不互相遮蔽。
_LATEST = text(
    "SELECT DISTINCT ON (app_id, preset) app_id, preset, passed, exit_code, duration_seconds, "
    "tested_at, fingerprint FROM app_test_result WHERE app_id = ANY(:ids) "
    "ORDER BY app_id, preset, tested_at DESC, id DESC")

_ROOTS = text(
    "SELECT a.id, w.root_path FROM app_project a JOIN workspace w ON w.id = a.workspace_id "
    "WHERE a.id = ANY(:ids)")


def arm_of(preset: str) -> str | None:
    """preset → 徽章臂名；非测试档返回 None（不进账、不参与判定）。"""
    return ARM_BY_PRESET.get(preset)


# 用例文件的认法：与 `run_check` 测试档的拒跑判据同一份出处（ADR-0098）。
# 前端跟 vitest 默认 include 对齐；后端要跟三套模板的实际落位对齐——
# pytest 认 `test_*.py`、surefire 认 `src/test/**`、vitest 认 `*.test.*`。
SPEC_SUFFIXES = (".spec.js", ".spec.ts", ".spec.jsx", ".spec.tsx",
                 ".test.js", ".test.ts", ".test.jsx", ".test.tsx")
ARM_ROOTS = {"backend": "backend/", "frontend": "frontend/src/"}


def is_spec_file(rel_path: str) -> bool:
    """给定工程内相对路径，判断它是不是用例文件（含 pytest/surefire 两种后端形态）。"""
    p = (rel_path or "").replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    if p.startswith("backend/"):
        rest = p[len("backend/"):]
        return (rest.startswith("src/test/") or name.endswith(SPEC_SUFFIXES)
                or (name.startswith("test_") and name.endswith(".py")))
    if p.startswith("frontend/src/"):
        return name.endswith(SPEC_SUFFIXES)
    return False


def classify_write(rel_path: str) -> tuple[str | None, bool]:
    """写路径 → `(受测栈, 是不是用例文件)`；栈为 None 表示这一笔不产生用例义务。

    `frontend/mobile/`（uni-app 工程）不在 `frontend/src/` 下，按已定口径不欠前端那一档。
    """
    p = (rel_path or "").replace("\\", "/").lstrip("./")
    for arm, root in ARM_ROOTS.items():
        if p.startswith(root):
            return arm, is_spec_file(p)
    return None, False


def has_specs(dir_path) -> bool:
    """目录树里有没有至少一条用例文件（`run_check` 拒跑判据与义务判定共用）。"""
    d = Path(dir_path)
    if not d.is_dir():
        return False
    return any(p.is_file() and p.name.endswith(SPEC_SUFFIXES) for p in d.rglob("*"))


def _scan_sources(root) -> list[tuple[str, str, os.stat_result | None]]:
    """受测面文件清单（`(POSIX 相对路径, 绝对路径, stat)`，按相对路径排序）——指纹与签名共用。

    用 `os.scandir` 递归并就地剪枝跳过依赖/构建/隐藏目录：`rglob("*")` 会先走进
    `node_modules` / `target` 再按路径过滤，还要给每个路径补一次独立 stat；而侧栏刷新
    每次都要对每个有测试账的应用走树。全程走字符串路径、不逐文件建 Path，stat 随清单带出。
    """
    base = os.path.abspath(os.fspath(root))
    entries: list[tuple[str, str, os.stat_result | None]] = []
    for tree in _FP_TREES:
        top = os.path.join(base, tree)
        if not os.path.isdir(top):
            continue
        stack = [(top, tree + "/")]
        while stack:
            d, rel_prefix = stack.pop()
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in _FP_SKIP_DIRS and not entry.name.startswith("."):
                            stack.append((entry.path, rel_prefix + entry.name + "/"))
                        continue
                    name = entry.name
                    if (os.path.splitext(name)[1] in _FP_SKIP_SUFFIX
                            or name in _FP_SKIP_NAMES or not entry.is_file(follow_symlinks=True)):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=True)
                    except OSError:
                        st = None             # 摸不到属性也当「变过」，宁可多算一次
                    entries.append((rel_prefix + name, entry.path, st))
    entries.sort(key=lambda item: item[0])
    return entries


def tree_signature(root) -> tuple:
    """便宜粗判（只 stat 不读内容）：数量/总字节/最新 mtime/路径集，任一变了才重算哈希。"""
    files = _scan_sources(root)
    total = 0
    newest = 0
    for _, _, st in files:
        if st is None:
            newest = max(newest, 1)        # 摸不到属性也当「变过」，宁可多算一次
            continue
        total += st.st_size
        newest = max(newest, st.st_mtime_ns)
    paths = hashlib.sha256("\n".join(rel for rel, _, _ in files).encode("utf-8")).hexdigest()[:16]
    return (len(files), total, newest, paths)


def source_fingerprint(root) -> str:
    """受测源码面的内容指纹（唯一出处，写侧与读侧共用）。

    路径本身参与哈希：只改名不改内容也算变了——文件名在 Java/TS 里是接线的一部分
    （包名、导入路径），改了名旧账就不再对应当前工程。
    """
    h = hashlib.sha256()
    for rel, path, _ in _scan_sources(root):
        try:
            data = Path(path).read_bytes()
        except OSError:
            data = b"<unreadable>"       # 瞬时句柄（Windows 上写一半被扫到）也要有个确定结论
        h.update(f"{rel}\0{len(data)}\0{hashlib.sha256(data).hexdigest()}\n".encode("utf-8"))
    return h.hexdigest()


def current_fingerprint(root) -> str:
    """读侧指纹：树签名一致就复用上次哈希，签名变了立刻重算（无时间窗滞后）。"""
    key = str(Path(root))
    sig = tree_signature(root)
    hit = _fp_cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    fp = source_fingerprint(root)
    _fp_cache[key] = (sig, fp)
    return fp


def refresh_fingerprint(root) -> str:
    """写侧指纹：当场重算并**回填缓存**——刚跑完就按旧签名比对，会让新账一落地就显示已过期。"""
    key = str(Path(root))
    fp = source_fingerprint(root)
    _fp_cache[key] = (tree_signature(root), fp)
    return fp


def clear_fingerprint_cache() -> None:
    _fp_cache.clear()


async def record_result(session_factory, *, app_id: int, preset: str, passed: bool,
                        exit_code: int | None = None, duration_seconds: float | None = None,
                        fingerprint: str = "", output_tail: str = "") -> None:
    """写一行账；任何失败只记日志（旁路纪律，见模块 docstring）。"""
    if session_factory is None:
        return
    try:
        async with session_factory() as s:
            await s.execute(_INSERT, {"app": app_id, "preset": preset, "passed": bool(passed),
                                      "code": exit_code, "secs": duration_seconds,
                                      "fp": fingerprint, "tail": output_tail})
            await s.commit()
    except Exception:
        logger.warning("测试账本写入失败（不影响本次自检）app=%s preset=%s", app_id, preset,
                       exc_info=True)


async def latest_map(session_factory, app_ids: list[int]) -> dict[int, dict[str, dict]]:
    """每个应用的两个测试档各自最近一次（一次查全部再拼，不逐应用查库）。"""
    if not app_ids:
        return {}
    async with session_factory() as s:
        rows = (await s.execute(_LATEST, {"ids": list(app_ids)})).mappings().all()
    out: dict[int, dict[str, dict]] = {}
    for r in rows:
        arm = arm_of(r["preset"])
        if arm is None:
            continue
        out.setdefault(int(r["app_id"]), {})[arm] = dict(r)
    return out


def _arm(row: dict | None, current_fp: str | None = None) -> dict:
    """行 → 卡片可读的臂状态；`passed=null` 就是「从未跑过」，不是 false。

    `stale` 只在拿得到当前指纹时判定：取不到工程根宁可报「不过期」，也不要在盘都摸不着时
    给一个永远消不掉的过期标记。
    """
    if not row:
        return dict(_EMPTY_ARM)
    at = row.get("tested_at")
    stale = bool(current_fp) and (row.get("fingerprint") or "") != current_fp
    return {"passed": bool(row["passed"]), "exit_code": row.get("exit_code"),
            "tested_at": at.isoformat() if at is not None else None, "stale": stale}


HISTORY_MAX = 100
HISTORY_DEFAULT = 20


async def history(session_factory, app_id: int, *, preset: str | None = None,
                  limit: str | int = HISTORY_DEFAULT) -> list[dict]:
    """一个应用的测试历史（新→旧）。校验放在服务层：将来多开一个入口也不会漏拦。"""
    from app.deploy.errors import DeployError

    if preset is not None and preset not in TEST_PRESETS:
        raise DeployError(f"preset 只接受 {' / '.join(TEST_PRESETS)}", status=400)
    try:
        n = int(limit)
    except (TypeError, ValueError):
        raise DeployError(f"limit 必须是整数，收到 {limit!r}", status=400) from None
    if n < 1:
        raise DeployError("limit 至少为 1", status=400)
    sql = ("SELECT preset, passed, exit_code, duration_seconds, tested_at, output_tail "
           "FROM app_test_result WHERE app_id = :app")
    params: dict = {"app": app_id, "n": min(n, HISTORY_MAX)}
    if preset:
        sql += " AND preset = :preset"
        params["preset"] = preset
    sql += " ORDER BY tested_at DESC, id DESC LIMIT :n"
    async with session_factory() as s:
        rows = (await s.execute(text(sql), params)).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        at = d.get("tested_at")
        d["tested_at"] = at.isoformat() if at is not None else None
        out.append(d)
    return out


async def attach_status(session_factory, items: list[dict]) -> None:
    """给应用对象挂 `test_status`（列表 / 共享列表 / 详情共用一份判定）。

    导入工程整体给 `null`：`run_check` 预设不覆盖导入工程（ADR-0095），给它一颗永远「未跑」的
    徽章等于挂一个谁都完不成的靶。

    过期判定要扫源码树（`current_fingerprint`）：放到工作线程并发算，不能同步跑在事件循环里
    ——侧栏一次刷新会并发拉全部请求，一次同步走盘就把它们全堵住（实测 pms 单次 0.3s+）。
    """
    targets = [it for it in items if it.get("stack") != IMPORTED_STACK]
    latest = await latest_map(session_factory, [int(it["id"]) for it in targets])
    # 详情面（app_service.get_app）不带 root_path：只对**有账**的应用回表，没跑过的不扫盘
    need = [int(it["id"]) for it in targets if latest.get(int(it["id"])) and not it.get("root_path")]
    roots: dict[int, str] = {}
    if need:
        async with session_factory() as s:
            roots = {int(r[0]): r[1] for r in (await s.execute(_ROOTS, {"ids": need})).all()}
    fp_roots = {int(it["id"]): (it.get("root_path") or roots.get(int(it["id"])))
                for it in targets if latest.get(int(it["id"]))}
    fp_roots = {aid: root for aid, root in fp_roots.items() if root}
    unique_roots = sorted(set(fp_roots.values()))
    computed = await asyncio.gather(
        *(asyncio.to_thread(current_fingerprint, root) for root in unique_roots))
    fps = dict(zip(unique_roots, computed))
    for it in items:
        if it.get("stack") == IMPORTED_STACK:
            it["test_status"] = None
            continue
        aid = int(it["id"])
        got = latest.get(aid, {})
        root = fp_roots.get(aid)
        fp = fps.get(root) if (got and root) else None
        it["test_status"] = {"backend": _arm(got.get("backend"), fp),
                             "frontend": _arm(got.get("frontend"), fp)}
