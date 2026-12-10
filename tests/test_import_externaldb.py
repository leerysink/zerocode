# tests/test_import_externaldb.py
"""外部库连接登记（票 010-B / ADR-0084）——先钉纯函数那一半。

三条判据都是「写错就会伤人」的那类，所以每条都配反向半边：
- **dev ≠ prod 比三元组**：只比库名会把「两个实例上各有一个 prod」误拒，那是合法场景；
  反过来 host 相同库名不同必须放行（同一实例上两个库是直连模式的常态）。
- **平台托管档不许被牵连**：`db_mode` 不是 external 时，`dbs` 缺位是正常态，
  五栈与平台托管导入应用一个字节都不该因为这条新规则改变判定。
- **口令不进清单**：`app.json` 住在工作区里，AI 读得到目录；口令只走 `dbcred.*` 那条既有链。
"""
import pytest

from app.deploy import externaldb
from app.deploy.externaldb import (DEFAULT_CONTAINER_HOST, conn_from_raw, same_db_target,
                                   normalize_target)
from app.deploy.manifest import IMPORTED_STACK, manifest_from_v2, validate

WEB = [{"name": "web", "context": "app", "expose": True, "dev_mode": "build",
        "container_port": 8000, "health": ["/"], "env": {}}]

DEV_CONN = {"host": "10.0.0.5", "port": 3306, "database": "orders_dev", "user": "zc_ro",
            "engine": "mysql"}
PROD_CONN = {"host": "10.0.0.6", "port": 3306, "database": "orders_prod", "user": "zc_rw",
             "engine": "mysql"}


def manifest_with(dbs, db_mode="external"):
    return manifest_from_v2({"schema": "zc-app/2", "slug": "ext", "name": "外部",
                             "stack": IMPORTED_STACK, "db_mode": db_mode,
                             "ports": {"prod": 8210, "dev": 8211},
                             "services": WEB, "infra": [], "dbs": dbs})


def problems_with(dbs, db_mode="external"):
    return validate(manifest_with(dbs, db_mode))


# ---- 三元组判定（ADR-0084 决策 3）----

def test_same_host_and_database_but_different_port_is_not_the_same_db():
    """判定强度不够的硬校验比没有硬校验更糟：同名不同实例是合法场景。"""
    dev = conn_from_raw({**DEV_CONN, "host": "db.internal", "port": 5432, "database": "orders"})
    prod = conn_from_raw({**PROD_CONN, "host": "db.internal", "port": 5433, "database": "orders"})
    assert same_db_target(dev, prod) is False


def test_same_host_port_database_is_the_same_db_even_if_the_user_differs():
    """同一个库换个账号仍是同一个库——照 ADR-0083 决策 3 必须拒（预览写入直达生产数据）。"""
    dev = conn_from_raw({**DEV_CONN, "host": "db.internal", "port": 5432, "database": "orders",
                         "user": "zc_ro"})
    prod = conn_from_raw({**PROD_CONN, "host": "db.internal", "port": 5432, "database": "orders",
                          "user": "zc_rw"})
    assert same_db_target(dev, prod) is True


def test_target_triple_is_normalized_before_compare():
    """host 大小写与结尾点、port 字符串形态，都不许把同库伪装成两个库。"""
    dev = {"host": "DB.Internal.", "port": "5432", "database": "orders"}
    prod = {"host": "db.internal", "port": 5432, "database": "orders"}
    assert normalize_target(dev) == normalize_target(prod) == ("db.internal", 5432, "orders")


def test_blank_port_normalizes_to_the_engine_default():
    assert normalize_target({"host": "h", "database": "d", "engine": "postgres"})[1] == 5432
    assert normalize_target({"host": "h", "database": "d", "engine": "mysql"})[1] == 3306


# ---- 清单校验（复用 `validate` 这条既有接缝，起栈与发布处自动同判）----

def test_external_without_connections_is_a_problem():
    got = problems_with({})
    assert any("dev" in p for p in got) and any("prod" in p for p in got), got


def test_external_with_only_one_side_is_a_problem():
    got = problems_with({"dev": DEV_CONN})
    assert any("prod" in p for p in got), got


def test_external_same_target_is_blocked_by_name():
    got = problems_with({"dev": DEV_CONN, "prod": {**PROD_CONN, "database": "orders_dev",
                                                   "host": DEV_CONN["host"],
                                                   "port": DEV_CONN["port"]}})
    assert any("同一个库" in p for p in got), got


def test_external_missing_required_field_is_a_problem():
    got = problems_with({"dev": {k: v for k, v in DEV_CONN.items() if k != "database"},
                         "prod": PROD_CONN})
    assert any("database" in p for p in got), got


def test_external_rejects_a_password_inside_the_manifest():
    """口令不进 app.json：工作区里 AI 读得到，它只该住 dbcred.* 与 deploy/.env。"""
    got = problems_with({"dev": {**DEV_CONN, "password": "s3cr3t"}, "prod": PROD_CONN})
    assert any("口令" in p or "password" in p for p in got), got
    assert "s3cr3t" not in "；".join(got)          # 报错文案里也不许把口令回显出来


@pytest.mark.parametrize("extra", [
    {"PASSWORD": "sneak"},                    # 大小写变体不算新键
    {"db_password": "sneak"},
    {"url": "postgresql://u:sneak@10.0.0.5/d"},   # 整条连接串塞进来也一样
])
def test_credential_shaped_keys_are_rejected_not_just_the_literal_one(extra):
    """只拦字面 `password` 键等于没拦：换个键名或塞一条 URL，口令就落进 AI 读得到的目录。"""
    got = problems_with({"dev": {**DEV_CONN, **extra}, "prod": PROD_CONN})
    assert any("口令" in p for p in got), got
    assert "sneak" not in "；".join(got)


def test_unknown_keys_in_a_registration_are_reported():
    """清单是人也能改的（票 008 的设计）：认不出的键必须响，不能静静留在 app.json 里。"""
    got = problems_with({"dev": {**DEV_CONN, "ssl_mode": "require"}, "prod": PROD_CONN})
    assert any("ssl_mode" in p for p in got), got



def test_external_port_out_of_range_is_a_problem():
    got = problems_with({"dev": {**DEV_CONN, "port": 70000}, "prod": PROD_CONN})
    assert any("端口" in p for p in got), got


def test_unknown_engine_is_named_in_the_problem():
    got = problems_with({"dev": {**DEV_CONN, "engine": "oracle"}, "prod": PROD_CONN})
    assert any("oracle" in p for p in got), got


# ---- 反向半边：不许牵连平台托管档与五栈 ----

def test_platform_mode_still_needs_no_connections():
    """db_mode 不是 external 时 dbs 缺位是正常态——新规则只能落在 external 分支上。"""
    assert problems_with({}, db_mode=None) == []


def test_v1_manifests_are_untouched_by_the_connection_rules():
    from app.deploy.manifest import manifest_from_stack
    m = manifest_from_stack({"schema": "zc-app/1", "slug": "mine", "name": "自建",
                             "stack": "vue3-fastapi", "scale": "small",
                             "ports": {"prod": 8210, "dev": 8211}})
    assert validate(m) == []


def test_container_host_defaults_but_is_respected_when_given():
    dev = conn_from_raw(DEV_CONN)
    assert dev["container_host"] == DEFAULT_CONTAINER_HOST
    given = conn_from_raw({**DEV_CONN, "container_host": "172.20.0.1"})
    assert given["container_host"] == "172.20.0.1"


# ---- 失败原因分判（ADR-0084 决策 4：不能只说"连不上"）----

@pytest.mark.parametrize("text,want", [
    ("could not translate host name \"db-x\"; Name or service not known", "dns"),
    ("dial error: dial tcp: lookup db-x: no such host", "dns"),
    ("Connection refused", "port"),
    ("No route to host", "port"),
    ("connection to server at \"10.0.0.5\" timed out", "port"),
    ("password authentication failed for user \"zc_ro\"", "auth"),
    ("Access denied for user 'zc_ro'@'172.17.0.3' (using password: YES)", "auth"),
    ('database "orders_dev" does not exist', "database"),
    ('no pg_hba.conf entry for host "172.17.0.3", user "zc_ro"', "source"),
    ("Host '172.17.0.3' is not allowed to connect to this MySQL server", "source"),
    ("一些完全没见过的报错", "unknown"),
])
def test_failure_reason_is_classified(text, want):
    assert externaldb.classify_failure(text) == want


def test_source_is_not_folded_into_auth():
    """两者用户动作完全相反：改口令 vs 放开来源。合成一个「连不上」等于把人推向无效动作。"""
    assert (externaldb.classify_failure("Host '172.17.0.3' is not allowed to connect")
            != externaldb.classify_failure("password authentication failed for user \"a\""))


# ---- 双探对照（判据来自两侧探测结果的**差**）----

def _side(side, layer, ok, reason=None, detail=""):
    return {"side": side, "layer": layer, "ok": ok, "reason": reason, "detail": detail}


def report(host, container, engine="postgres"):
    return externaldb.explain_probes({"dev": host}, {"dev": container}, engine=engine)


def test_both_sides_pass_is_ok():
    got = report(_side("host", "handshake", True), _side("container", "handshake", True))
    assert got["ok"] is True and got["reason"] is None


def test_host_refused_points_at_the_address_not_the_password():
    got = report(_side("host", "tcp", False, "port", "Connection refused"), None)
    assert got["reason"] == "port"
    assert "地址" in got["message"] or "端口" in got["message"]
    assert "口令" not in got["message"]          # 别把用户推向改一个本来就对的密码


def test_container_only_failure_points_at_the_container_address():
    """宿主通、容器不通（TCP 层）→ 是容器视角那个地址不可达，不是用户的密码错。"""
    got = report(_side("host", "handshake", True), _side("container", "tcp", False, "port"))
    assert got["reason"] == "container_address"
    assert "容器" in got["message"] and "extra_hosts" in got["fix"]


def test_container_side_dns_failure_is_still_a_container_address_problem():
    """Linux 上 `host.docker.internal` 根本不解析，而 PG 的容器侧探测是 handshake 层。

    只按 `layer == "tcp"` 触发的话，这条会报成「域名解析不出来」，ADR-0084 决策 1 那句
    extra_hosts 提示就永远出不来——用户面对的是一个他不知道要去改的字段。
    """
    got = report(_side("host", "handshake", True),
                 _side("container", "handshake", False, "dns",
                       'could not translate host name "host.docker.internal"'))
    assert got["reason"] == "container_address"
    assert "extra_hosts" in got["fix"]
    assert 'could not translate' in got["message"]      # 原文仍要带上，判据不丢信息


def test_host_side_dns_failure_is_not_relabeled():
    """反向半边：换地址的是容器那一侧，宿主侧解析不出来就是域名写错了。"""
    got = report(_side("host", "handshake", False, "dns", "no such host"), None)
    assert got["reason"] == "dns"


def test_a_port_number_1130_in_the_detail_is_not_read_as_the_source_whitelist():
    """裸错误码做子串会误伤：登记端口正好是 1130 时，「连不上」会被报成「来源没放开」。"""
    assert externaldb.classify_failure(
        "connection to server at \"10.0.0.5:1130\" failed: Connection refused") == "port"
    assert externaldb.classify_failure(
        "Host '172.17.0.3' is not allowed to connect to this MySQL server") == "source"


def test_a_port_number_1045_in_the_detail_is_not_read_as_a_wrong_password():
    assert externaldb.classify_failure(
        "connection to 10.0.0.5:1045 timed out") == "port"
    assert externaldb.classify_failure(
        'FATAL: password authentication failed for user "zc_ro"') == "auth"



def test_container_handshake_refused_points_at_the_source_whitelist():
    """两侧 TCP 都通、容器侧握手被「来源」拒 → 这才是白名单，且要给一条用户自己跑的 GRANT。"""
    got = report(_side("host", "handshake", True),
                 _side("container", "handshake", False, "source",
                       'no pg_hba.conf entry for host "172.17.0.3"'))
    assert got["reason"] == "source"
    assert "来源" in got["message"]
    assert got["fix"] and "GRANT" not in got["fix"]      # PG 侧要的是 pg_hba，不是 GRANT
    assert "不会代你执行" in got["fix"]


def test_mysql_container_source_failure_gets_a_grant_hint():
    got = report(_side("host", "handshake", True),
                 _side("container", "handshake", False, "source",
                       "Host '172.17.0.3' is not allowed to connect"), engine="mysql")
    assert got["reason"] == "source"
    assert "mysql.user" in got["fix"] or "GRANT" in got["fix"]
    assert "不会代你执行" in got["fix"]


def test_wrong_password_is_reported_as_password_not_unreachable():
    """票面验收点：故意给错口令时报的是「口令」而不是「连不上」。"""
    got = report(_side("host", "handshake", False, "auth", "password authentication failed"),
                 _side("container", "handshake", False, "auth"))
    assert got["reason"] == "auth"
    assert "口令" in got["message"] and "连不上" not in got["message"]


def test_port_only_layers_say_so_instead_of_claiming_connectivity():
    """两侧都只到端口级时不许写成「连通」——没握手就分不开口令与来源。"""
    got = externaldb.explain_probes(
        {"dev": _side("host", "tcp", True)}, {"dev": _side("container", "tcp", True)},
        engine="oracle")
    assert got["ok"] is True and got["layer"] == "tcp"
    assert "握手" in got["message"], got


def test_report_names_which_side_failed():
    """用户看到红的第一个反应是「平台坏了」——不说清是哪一侧失败，判据就白做了。"""
    got = externaldb.explain_probes(
        {"dev": _side("host", "handshake", True), "prod": _side("host", "handshake", True)},
        {"dev": _side("container", "handshake", True),
         "prod": _side("container", "handshake", False, "auth")})
    assert got["ok"] is False
    assert "prod" in got["message"] and "dev" not in got["message"].split("prod")[0]


# ---- 探测本体（IO 那半）：命令形状是这条票最容易被无声拆掉的地方 ----
#
# 「宿主侧 + 容器侧各探一次」这个性质一旦退化——容器侧改用宿主的一次 socket 探——
# 所有断言照样绿、预检照样全过，而交付出去的应用起栈连不上。所以这几组直接钉命令本身。

DEV_PG = {"host": "10.0.0.5", "port": 5432, "database": "orders_dev", "user": "zc_ro",
          "engine": "postgres", "container_host": "10.0.0.5", "container_port": 5432}


async def _noop():
    return None


class Recorder:
    def __init__(self, code=0, out="", err=""):
        self.calls = []
        self.code, self.out, self.err = code, out, err

    async def __call__(self, *args, **kw):
        self.calls.append([str(a) for a in args])
        return self.code, (self.err or self.out)


async def test_container_probe_runs_inside_a_container(monkeypatch):
    rec = Recorder(out="accepts")
    monkeypatch.setattr(externaldb, "_docker", rec)
    monkeypatch.setattr(externaldb, "_prepare_probe_image", _noop)
    got = await externaldb.probe_container_side("dev", DEV_PG, "pw")
    assert got["ok"] is True and got["layer"] == "handshake"
    args = rec.calls[0]
    assert args[0] == "run" and "--rm" in args
    # 关键的一条：必须挂进容器网络里跑，否则它探的还是宿主命名空间，等于没做这半边
    assert "zcnet" in args, args
    # 真栈验收抓出来的那条：镜像默认 CMD 是 /run.sh（跑迁移的），不覆盖入口探测就变成执行迁移
    assert "--entrypoint" in args and args[args.index("--entrypoint") + 1] == "psql", args
    assert "-e" in args and any(a.startswith("PGPASSWORD=") for a in args), args
    joined = " ".join(args)
    assert "-h 10.0.0.5" in joined and "-d orders_dev" in joined


async def test_container_probe_classifies_the_engine_error(monkeypatch):
    rec = Recorder(code=2, err='psql: FATAL: no pg_hba.conf entry for host "172.17.0.3"')
    monkeypatch.setattr(externaldb, "_docker", rec)
    monkeypatch.setattr(externaldb, "_prepare_probe_image", _noop)
    got = await externaldb.probe_container_side("dev", DEV_PG, "pw")
    assert got["ok"] is False and got["reason"] == "source"


async def test_container_probe_for_mysql_is_port_level_only(monkeypatch):
    """诚实的不对称（ADR-0087 决策 5）：迁移那个镜像里没有 MySQL 客户端，
    容器侧只能探端口。口令与来源这两类在容器侧判不出，得靠宿主侧握手与真实执行。"""
    rec = Recorder(code=0)
    monkeypatch.setattr(externaldb, "_docker", rec)
    monkeypatch.setattr(externaldb, "_prepare_probe_image", _noop)
    conn = {**DEV_PG, "engine": "mysql", "container_host": "host.docker.internal",
            "container_port": 3306}
    got = await externaldb.probe_container_side("dev", conn, "pw")
    assert got["ok"] is True and got["layer"] == "tcp"
    joined = " ".join(rec.calls[0])
    assert "nc " in joined and "3306" in joined and "psql" not in joined
    assert rec.calls[0][rec.calls[0].index("--entrypoint") + 1] == "sh", rec.calls[0]


async def test_host_probe_uses_the_registered_address(monkeypatch):
    """宿主侧必须探登记的那个 host，而不是平台自己的实例——这正是本票要修的旧假设。"""
    seen = {}

    async def fake(host, port, user, password, database, timeout):
        seen.update(host=host, port=port, user=user, db=database, pw=password)
        return True, ""
    monkeypatch.setattr(externaldb, "_pg_handshake", fake)
    got = await externaldb.probe_host_side("dev", DEV_PG, "pw")
    assert got["ok"] is True
    assert seen == {"host": "10.0.0.5", "port": 5432, "user": "zc_ro",
                    "db": "orders_dev", "pw": "pw"}


async def test_host_probe_maps_a_dns_failure(monkeypatch):
    async def miss(host, port, user, password, database, timeout):
        return False, 'could not translate host name "db-x": Name or service not known'
    monkeypatch.setattr(externaldb, "_pg_handshake", miss)
    got = await externaldb.probe_host_side("dev", DEV_PG, "pw")
    assert got["ok"] is False and got["reason"] == "dns"


async def test_host_probe_for_mysql_now_does_a_real_handshake(monkeypatch):
    """票 011 引了驱动：端口通不等于账号登得进去，宿主侧必须走到握手层。"""
    seen = {}

    async def hs(host, port, user, password, database, timeout):
        seen.update(host=host, port=port, pw=password)
        return True, ""

    async def no_tcp(*a, **kw):
        raise AssertionError("MySQL 宿主侧不该只探端口")
    monkeypatch.setattr(externaldb, "_mysql_handshake", hs)
    monkeypatch.setattr(externaldb, "_tcp_reachable", no_tcp)
    got = await externaldb.probe_host_side("dev", {**DEV_PG, "engine": "mysql"}, "pw")
    assert got["ok"] is True and got["layer"] == "handshake", got
    assert seen["host"] == DEV_PG["host"], seen


async def test_undelivered_engine_still_degrades_to_the_port(monkeypatch):
    """反向半边：没有驱动的引擎只到端口级，并如实标 layer=tcp。"""
    async def ok(host, port, timeout):
        return True, ""
    monkeypatch.setattr(externaldb, "_tcp_reachable", ok)
    got = await externaldb.probe_host_side("dev", {**DEV_PG, "engine": "oracle"}, "pw")
    assert got["ok"] is True and got["layer"] == "tcp", got


async def test_host_probe_is_bounded(monkeypatch):
    """没有超时的预检会把一次点击挂死：探不到就报，别等人去杀进程。"""
    async def hang(host, port, timeout):
        import asyncio
        await asyncio.sleep(5)
    monkeypatch.setattr(externaldb, "_tcp_reachable", hang)
    got = await externaldb.probe_host_side("dev", {**DEV_PG, "engine": "oracle"}, "pw",
                                           timeout=0.2)
    assert got["ok"] is False and got["reason"] == "port"


async def test_probe_all_runs_both_sides_for_both_envs(monkeypatch):
    """两侧 × 两环境 = 四次探测，一次都不能省：少一次就是交付一个不可证的「预检全绿」。"""
    seen = []

    async def h(env, conn, password, **kw):
        seen.append(("host", env))
        return _side("host", "handshake", True)

    async def c(env, conn, password, **kw):
        seen.append(("container", env))
        return _side("container", "handshake", True)
    monkeypatch.setattr(externaldb, "probe_host_side", h)
    monkeypatch.setattr(externaldb, "probe_container_side", c)
    conns = {"dev": DEV_PG, "prod": {**DEV_PG, "database": "orders_prod"}}
    got = await externaldb.probe_all(conns, {"dev": "pw", "prod": "pw2"})
    assert sorted(seen) == [("container", "dev"), ("container", "prod"),
                            ("host", "dev"), ("host", "prod")], seen
    assert got["ok"] is True
    assert set(got["host"]) == {"dev", "prod"} and set(got["container"]) == {"dev", "prod"}


