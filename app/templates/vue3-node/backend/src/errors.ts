// 业务错误的唯一出口：service 层抛 AppError(status, message)，HTTP 形状由 toHttpError 统一翻译。
//
// service 不该知道 Express，路由也不该到处写 try/catch——Express 5 本来就会把 async handler
// 的 rejection 转给错误中间件，这里只需要一个能携带状态码的 Error 子类，加上唯一的形状映射。
// index.ts 的错误中间件与 tests/notes.test.ts 的测试替身都用 toHttpError：映射只写这一份，
// 改错误形状时才不会一处改一处漏。
export class AppError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
    this.name = 'AppError'
  }
}

export function toHttpError(err: unknown): { status: number; body: { error: string } } {
  const detail = err as { status?: number; statusCode?: number; message?: string } | null
  const raw = detail?.status ?? detail?.statusCode ?? 500
  const status = raw >= 400 && raw < 600 ? raw : 500
  return {
    status,
    body: { error: status < 500 ? detail?.message ?? '请求不合法' : '服务器内部错误' },
  }
}
