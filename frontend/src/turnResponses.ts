export function replaceMode<T, M extends string>(
  responses: Partial<Record<M, T>>, mode: M, response: T,
): Partial<Record<M, T>> {
  return { ...responses, [mode]: response }
}

