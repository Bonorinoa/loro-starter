# Joining the Private AI Network — Member Guide (1-Pager)

*Template for onboarding a non-technical friend or family member onto a Loro hub. Replace `<bracketed>` placeholders before sharing.*

---

## What You Are Joining

You are being invited to use **<Assistant Name>**, a private personal AI assistant running on our own server instead of a commercial subscription app.

- **How you talk to it:** Tap one icon on your phone's home screen (Push-to-Talk voice + readable reply cards) or message it on Telegram for async text and alerts.
- **Zero maintenance on your side:** You never configure servers, API keys, or software updates.

---

## Setup in 5 Minutes

1. **Accept the private-network invite:** Open the **Tailscale** invite link sent by `<Owner Name>` and sign in with your own Google/Apple/GitHub account. *(Never share one login — your own login is what keeps your memory private.)*
2. **Install Tailscale:** Install the Tailscale app on your phone (App Store / Play Store) and optionally your laptop. Sign in and turn the VPN switch **On**.
3. **Open the Push-to-Talk app:** In your phone browser, open `https://<hub-name>.<tailnet-name>.ts.net/`.
4. **Add to Home Screen:**
   - **iPhone (Safari):** Tap the **Share** icon → **Add to Home Screen**.
   - **Android (Chrome):** Tap the **⋮ menu** → **Add to Home screen / Install app**.
5. **Test one turn:** Tap the icon, hold the button, ask a simple question (e.g., *"What time is it in Tokyo?"*), and release.

---

## Privacy, Boundaries & Your Consent

Before using the assistant regularly, here is exactly what is private, what is shared, and what you control:

| Question | Exact Answer |
|---|---|
| **Can `<Owner Name>` see my private chats or memory?** | Your assistant runs in an **isolated per-user profile** (`<your-profile>`). Your 1:1 chats and saved facts are strictly separated from every other member's profile. |
| **Can my phone reach `<Owner Name>`'s laptop or server shell?** | **No.** Network ACLs restrict your devices to the assistant's HTTPS port only — and vice versa, the network cannot read your other phone traffic. |
| **What does Tailscale "always on" cost me?** | A small VPN icon/notification and minimal battery use. The hub can see whether your device is online on the private mesh, nothing else. |
| **What leaves our server?** | Voice-to-text (if cloud STT is enabled) and non-private reasoning turns sent to open-weight zero-data-retention (ZDR) endpoints. Sensitive/PII-flagged turns stay local or are blocked from cloud export. |
| **Group rooms & passive listening** | **Opt-in only.** A shared group channel never reads your private 1:1 memory, and overheard voice is never stored or logged unless you explicitly opt in. |
| **Can I opt out anytime?** | **Yes.** Turn off Tailscale or tell `<Owner Name>` to revoke your share and delete your profile folder — instant, zero lock-in. |
