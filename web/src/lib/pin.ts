// The control PIN is kept in sessionStorage: forgotten when the tab closes.
const PIN_KEY = "ray-vault-control-pin";

export function storedPin(): string | null {
  try {
    return sessionStorage.getItem(PIN_KEY);
  } catch {
    return null;
  }
}

export function storePin(pin: string | null) {
  try {
    if (pin) sessionStorage.setItem(PIN_KEY, pin);
    else sessionStorage.removeItem(PIN_KEY);
  } catch {}
}
