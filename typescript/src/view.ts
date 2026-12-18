/**
 * How current a view is.
 *
 * - `syncing`: waiting for a snapshot or a resume. `value` is the last one known, if any.
 * - `live`: following the server.
 * - `stale`: the connection dropped. `value` is what was last known.
 * - `failed`: the server refused the subscription. `error` says why.
 */
export type Sync = "syncing" | "live" | "stale" | "failed";

type Listener<T> = (view: View<T>) => void;

/**
 * A live view of a subscription: the snapshot folded with every later
 * event, in order. It stays readable while the connection is down and
 * says so in `sync`.
 */
export class View<T> {
  #value: T | undefined = undefined;
  #sync: Sync = "syncing";
  #error: string | undefined = undefined;
  #sequence: number | null | undefined = undefined;
  #listeners = new Set<Listener<T>>();
  #closed = false;
  readonly #onClose: () => void;

  /** @internal */
  constructor(onClose: () => void) {
    this.#onClose = onClose;
  }

  /** The current value: `undefined` until the first snapshot arrives, and after the server's log changed under it. */
  get value(): T | undefined {
    return this.#value;
  }

  get sync(): Sync {
    return this.#sync;
  }

  /** Why the server refused the subscription, when `sync` is `failed`. */
  get error(): string | undefined {
    return this.#error;
  }

  /** The last log sequence folded in: `null` for a snapshot of an empty log, `undefined` before any. */
  get sequence(): number | null | undefined {
    return this.#sequence;
  }

  get closed(): boolean {
    return this.#closed;
  }

  /** Calls `listener` on every change. Returns a function that stops it. */
  onChange(listener: Listener<T>): () => void {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }

  /** Resolves with the value once `ready` holds for the view, checking now and on every change. Rejects if the view closes or fails first. */
  until(ready: (value: T, view: View<T>) => boolean): Promise<T> {
    return new Promise((resolve, reject) => {
      const check = (): boolean => {
        if (this.#value !== undefined && ready(this.#value, this)) {
          resolve(this.#value);
          return true;
        }
        if (this.#closed || this.#sync === "failed") {
          reject(new Error(this.#closed ? "The view closed." : `The subscription failed: ${this.#error}`));
          return true;
        }
        return false;
      };
      if (check()) return;
      const stop = this.onChange(() => check() && stop());
    });
  }

  /** Resolves once the view is live and has folded `sequence`, such as an accepted command's `through`. */
  reached(sequence: number | null | undefined): Promise<T> {
    return this.until((_, v) => v.sync === "live" && (sequence == null || (v.sequence ?? 0) >= sequence));
  }

  /** Yields the view now and on every change, until it closes. A slow reader skips to the latest value. */
  async *[Symbol.asyncIterator](): AsyncGenerator<View<T>> {
    let wake: (() => void) | undefined;
    let dirty = true;
    const stop = this.onChange(() => {
      dirty = true;
      wake?.();
    });
    try {
      while (!this.#closed) {
        if (!dirty) await new Promise<void>((r) => (wake = r));
        wake = undefined;
        dirty = false;
        if (!this.#closed) yield this;
      }
    } finally {
      stop();
    }
  }

  /** Ends the subscription. */
  close(): void {
    if (this.#closed) return;
    this.#closed = true;
    this.#onClose();
    this.#emit();
    this.#listeners.clear();
  }

  /** @internal */
  _set(change: { value?: T | undefined; sync?: Sync; error?: string; sequence?: number | null | undefined }): void {
    if ("value" in change) this.#value = change.value;
    if (change.sync) this.#sync = change.sync;
    if (change.sync && change.sync !== "failed") this.#error = undefined;
    if (change.error !== undefined) this.#error = change.error;
    if ("sequence" in change) this.#sequence = change.sequence;
    this.#emit();
  }

  #emit(): void {
    for (const listener of [...this.#listeners]) guard(() => listener(this));
  }
}

/** Runs a caller's listener so that a throw surfaces as an uncaught error without leaving the client half-updated. */
export function guard(listener: () => void): void {
  try {
    listener();
  } catch (error) {
    queueMicrotask(() => {
      throw error;
    });
  }
}
