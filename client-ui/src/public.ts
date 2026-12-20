// Server-rendered public pages share the portal theme without mounting the SPA.
import "./styles.css";

const invitation = document.querySelector<HTMLFormElement>("#open-invitation");
if (invitation) {
  // Keep the bearer credential out of access logs, referrers and history.
  invitation.querySelector<HTMLInputElement>("[name=token]")!.value = window.location.hash.slice(1);
  window.history.replaceState(null, "", window.location.pathname);
  invitation.requestSubmit();
}
const toggle = document.querySelector<HTMLInputElement>("#show-invite-passwords");
toggle?.addEventListener("change", () => {
  document.querySelectorAll<HTMLInputElement>("[autocomplete=new-password]").forEach((input) => {
    input.type = toggle.checked ? "text" : "password";
  });
});
