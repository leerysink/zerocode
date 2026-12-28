#!/usr/bin/env bash
# 修复 PostgreSQL 16 的 collation version mismatch（glibc 升级后 CREATE DATABASE ... TEMPLATE template1 报错）。
# 用法（线上宿主机 root）：先备份，再执行：
#   bash fix_pg_collation.sh --dry-run   # 仅打印将要处理的库，不做任何修改
#   bash fix_pg_collation.sh             # 刷新所有库的 datcollversion、重建索引、刷新 libc collation 版本
set -eu

PG_CONTAINER="${PG_CONTAINER:-zerocode-pg16}"

if [ "${ZC_PG_COLLATION_INSIDE:-0}" != "1" ]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "找不到 docker，请在线上宿主机 root 下执行" >&2
    exit 1
  fi
  if ! docker inspect "$PG_CONTAINER" >/dev/null 2>&1; then
    echo "找不到容器：$PG_CONTAINER" >&2
    exit 1
  fi
  exec docker exec -i -e ZC_PG_COLLATION_INSIDE=1 "$PG_CONTAINER" sh -s -- "$@" < "$0"
fi

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) echo "用法: bash $0 [--dry-run]"; exit 0 ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

export PGPASSWORD="${POSTGRES_PASSWORD:-}"
psql_q() {
  psql -X -q -v ON_ERROR_STOP=1 -At -U "${POSTGRES_USER:-zerocode}" "$@"
}

if [ "$(psql_q -d postgres -c 'SELECT rolsuper FROM pg_roles WHERE rolname = current_user')" != "t" ]; then
  echo "数据库用户 ${POSTGRES_USER:-} 不是超级用户，无法执行 ALTER DATABASE" >&2
  exit 1
fi

ACTUAL="$(psql_q -d postgres -c "SELECT pg_collation_actual_version((SELECT oid FROM pg_collation WHERE collname = 'default' LIMIT 1))")"
case "$ACTUAL" in
  ''|*[!0-9.]*)
    echo "取不到系统 collation 实际版本（返回：$ACTUAL）" >&2
    exit 1
    ;;
esac

MISMATCHED="$(psql_q -d postgres -F '|' -c "
SELECT datname, datcollversion, datistemplate, datallowconn
FROM pg_database
WHERE datcollversion IS NOT NULL
  AND datcollversion <> '$ACTUAL'
ORDER BY datname")"

if [ -z "$MISMATCHED" ]; then
  echo "所有数据库的 datcollversion 已与系统实际版本（$ACTUAL）一致，无需处理。"
  exit 0
fi

echo "系统 collation 实际版本：$ACTUAL"
echo "datcollversion 不一致、需要刷新的数据库："
printf '%s\n' "$MISMATCHED" | while IFS='|' read -r db ver tpl allow; do
  suffix=""
  if [ "$tpl" = "t" ]; then suffix=" [template]"; fi
  printf '  - %-40s %s -> %s%s\n' "$db" "$ver" "$ACTUAL" "$suffix"
done

if [ "$DRY_RUN" = "1" ]; then
  echo "[dry-run] 将刷新上述数据库的 collation version，并对其中可连接的非模板库执行 REINDEX (CONCURRENTLY) DATABASE 及刷新 libc collation 版本。"
  exit 0
fi

echo ">>> [1/3] 刷新所有数据库的 datcollversion（含 template1）..."
psql_q -d postgres <<'SQL'
SELECT format('ALTER DATABASE %I REFRESH COLLATION VERSION;', datname)
FROM pg_database d
WHERE d.datcollversion IS NOT NULL
  AND d.datcollversion <> (
    SELECT pg_collation_actual_version((SELECT oid FROM pg_collation WHERE collname = 'default' LIMIT 1))
  )
ORDER BY datname
\gexec
SQL

LEFT="$(psql_q -d postgres -c "SELECT count(*) FROM pg_database WHERE datcollversion IS NOT NULL AND datcollversion <> '$ACTUAL'")"
if [ "$LEFT" != "0" ]; then
  echo "刷新后仍有 $LEFT 个数据库版本不一致，停止执行。" >&2
  exit 1
fi
echo "    已刷新 $(printf '%s\n' "$MISMATCHED" | wc -l | tr -d ' ') 个数据库。"

echo ">>> [2/3] 重建索引（REINDEX CONCURRENTLY DATABASE，跳过模板库/不可连接库）..."
FAILED=""
while IFS='|' read -r db ver tpl allow; do
  [ -n "$db" ] || continue
  if [ "$tpl" = "t" ] || [ "$allow" != "t" ]; then
    echo "    跳过 $db（模板库或禁止连接）"
    continue
  fi
  ident="\"$(printf '%s' "$db" | sed 's/"/""/g')\""
  echo "    REINDEX $db ..."
  if ! psql_q -d "$db" -c "REINDEX (CONCURRENTLY) DATABASE $ident" >/dev/null; then
    echo "    失败：$db" >&2
    FAILED="$FAILED $db"
  fi
done <<EOF
$MISMATCHED
EOF

echo ">>> [3/3] 刷新各库中版本不一致的 libc collation（pg_collation.collversion）..."
while IFS='|' read -r db ver tpl allow; do
  [ -n "$db" ] || continue
  if [ "$allow" != "t" ]; then
    echo "    跳过 $db（禁止连接）"
    continue
  fi
  psql_q -d "$db" <<'SQL'
SELECT format('ALTER COLLATION %I.%I REFRESH VERSION;', n.nspname, c.collname)
FROM pg_collation c
JOIN pg_namespace n ON n.oid = c.collnamespace
WHERE c.collversion IS NOT NULL
  AND c.collversion <> pg_collation_actual_version(c.oid)
ORDER BY 1
\gexec
SQL
done <<EOF
$MISMATCHED
EOF

if [ -n "$FAILED" ]; then
  echo "完成，但以下数据库 REINDEX 失败：$FAILED" >&2
  echo "可在对应库重试：REINDEX (CONCURRENTLY) DATABASE \"库名\";" >&2
  exit 1
fi
echo "完成：collation version 已全部刷新，索引已重建。现在可以重试发布。"
