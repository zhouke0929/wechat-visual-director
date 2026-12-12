export function localEditPrefix(taskId: string, kind?: "body" | "metadata"): string {
  return `wvd:edits:${taskId}:${kind ? kind + ":" : ""}`;
}

// sessionStorage can be cloned when a user duplicates a tab. A fresh owner per
// document prevents two simultaneous writers from sharing the same scratch key.
export function newEditId(): string {
  return crypto.getRandomValues(new Uint32Array(4)).join("-");
}

export function listLocalEdits(prefix: string): string[] {
  try {
    return Object.keys(localStorage).filter(key => key.startsWith(prefix));
  } catch {
    return []; // Browser storage may be disabled.
  }
}

export function clearTaskEdits(taskId: string) {
  try {
    listLocalEdits(localEditPrefix(taskId)).forEach(key => localStorage.removeItem(key));
    return true;
  } catch {
    return false;
  }
}
