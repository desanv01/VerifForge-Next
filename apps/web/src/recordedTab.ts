// This half of the browser credential works only with the reader's HttpOnly
// cookie. Keep it scoped to the launching document's workspace and generation.
const isProof = (value: unknown): value is string =>
  typeof value === 'string' && /^[A-Za-z0-9_-]{43}$/.test(value)

function scope() {
  if (typeof document === 'undefined') return
  const meta = (name: string) => document.querySelector<HTMLMetaElement>(`meta[name="veriforge-${name}"]`)?.content
  const workspace = meta('workspace'), generation = meta('generation')
  if (meta('profile') === 'recorded' && workspace && generation) {
    return 'veriforge.reader.' + JSON.stringify([workspace, generation])
  }
}

let memoryOnly: { key: string; proof: string } | undefined

export function rememberTab(proof: unknown) {
  const key = scope()
  if (!key || !isProof(proof)) throw new Error('Pair this browser again.')
  try {
    sessionStorage.setItem(key, proof)
    memoryOnly = undefined
  } catch {
    // Browsers that block storage will require another pairing on reload.
    memoryOnly = { key, proof }
  }
}

export function tabHeaders(): Record<string, string> {
  const key = scope()
  if (!key) return {}
  let proof = memoryOnly?.key === key ? memoryOnly.proof : null
  try { proof ??= sessionStorage.getItem(key) } catch { /* Storage is optional. */ }
  return isProof(proof) ? { 'X-VF-Tab': proof } : {}
}
