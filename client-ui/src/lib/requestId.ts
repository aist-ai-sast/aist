/** `crypto.randomUUID` exists only on a secure origin; the admin may be served over plain HTTP. */
export const newRequestId = () =>
  crypto.randomUUID?.() ??
  `aist-${Array.from(crypto.getRandomValues(new Uint8Array(16)), (value) => value.toString(16).padStart(2, "0")).join("")}`;
