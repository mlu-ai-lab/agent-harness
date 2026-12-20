export function signInProvider() {
  const provider = process.env.WEB_SIGN_IN || "google";
  if (provider !== "google" && provider !== "tailscale") {
    throw new Error("WEB_SIGN_IN must be google or tailscale");
  }
  return provider;
}
