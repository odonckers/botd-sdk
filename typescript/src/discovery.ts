/** An untrusted, expiring suggestion. It cannot supply a contact key. */
export interface DiscoveryCandidate {
  readonly v: 1;
  readonly endpoint: string;
  readonly expires_at: number;
}

/** Decode one opted-in private offer offline. Recheck at selection using Unix milliseconds. */
export function discoveryCandidate(bytes: Uint8Array, now: number): DiscoveryCandidate | undefined {
  if (bytes.length > 512 || !Number.isSafeInteger(now) || now < 0) return;
  try {
    const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
    const value = JSON.parse(text);
    // JSON.parse collapses duplicate keys and accepts 1.0 for version 1.
    const syntax = text.replace(/"(?:[^"\\]|\\.)*"/g, "");
    if (syntax.split(":").length !== 4 || /[.eE-]/.test(syntax)) return;
    const { v, endpoint, expires_at } = value;
    if (
      Object.keys(value).length !== 3 ||
      v !== 1 ||
      typeof endpoint !== "string" ||
      !Number.isSafeInteger(expires_at) ||
      expires_at <= now ||
      expires_at - now > 120000
    )
      return;
    const parts = endpoint.split(":");
    const host = parts[0]!,
      port = parts[1];
    if (parts.length !== 2 || !port || !/^[1-9][0-9]{0,4}$/.test(port) || Number(port) > 65535 || host.length > 253)
      return;
    const labels = host.split(".");
    if (
      labels.length < 2 ||
      !/^[a-z]/.test(labels.at(-1)!) ||
      !labels.every((s) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(s))
    )
      return;
    return { v, endpoint, expires_at };
  } catch {
    return;
  }
}
