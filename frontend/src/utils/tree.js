// 文件树 → 文件与目录平铺列表（@补全数据源）
export function flattenTree(nodes, out = []) {
  for (const n of nodes || []) {
    if (n.type === 'file' || n.type === 'dir') out.push({ path: n.path, name: n.name })
    if (n.children) flattenTree(n.children, out)
  }
  return out
}
