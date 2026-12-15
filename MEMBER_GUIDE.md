# Member guide (template for an operator-adapted deployment)

**For the operator.** This is a template for the explanation you give a household member once *you have built and run your own deployment*. This repository does not install an assistant, a web app, a Telegram bot, or speech. Do not send this to anyone until every `<bracketed>` item is replaced with something that is true of your system, and every answer in the privacy table matches what you actually run. If you cannot answer a row, say so to the member instead of leaving the template's wording.

---

## Before you invite anyone: questions only you can answer

Write these down. The member is entitled to ask each one.

1. Who administers the host and the private network, and which accounts can log in to either?
2. Which model provider and route does the assistant use, and have you checked its current terms and the endpoint's retention metadata?
3. Is cloud speech-to-text or text-to-speech enabled? Which provider, and what are its retention terms? (These are not covered by the model routing's retention checks.)
4. Is Telegram enabled? If so, say plainly that it is not end-to-end encrypted for these chats and sits outside your private network.
5. What is backed up, who holds the decryption key, how long copies are kept, and how can a member's data be deleted, including from backups?
6. What happens when a model route is down or refuses a request? The starter router has no other route, so the turn fails. If you add a fallback, it must never send private, personal-data, or unknown-sensitivity content to a route that would receive it. Confirm what yours does.

---

## What you are being invited to

`<Owner Name>` runs `<Assistant Name>`, a personal AI assistant on `<describe the hardware or hosting>`, instead of a commercial subscription app.

- **How you reach it:** `<describe the surfaces that actually exist: for example a web app reached over the private network, or Telegram>`.
- **What you do not need to do:** `<state what you handle for the member, such as server setup, keys, and updates>`.

---

## Setup

`<Replace with the steps for your deployment. Typical items: accept the private-network invitation with your own account, install the network client app, open the address the operator gives you, and run one test question.>`

Use your own login. A shared login would defeat the separation of your data from other members' data.

---

## What is private, what is not

| Question | Honest answer |
|---|---|
| Can the operator see my chats and memory? | **Yes, technically.** Your data is kept in a separate profile from other members', and the software is designed so that other members' sessions cannot read it. But the operator, and anyone with administrator or root access to the host or to its backups, can read the files. Separation between members is not protection from the operator. `<Operator: state your own commitment about whether you will look, and under what circumstances.>` |
| What is sent off the server? | The text of what you say, along with recent conversation and saved notes for your profile, is sent to the model provider for each turn that uses a cloud route. The system is designed to send it only to an endpoint that is checked, through the retention metadata the provider publishes, to be a zero-data-retention route. That metadata is a published label. It is not proof of what a provider does. `<Operator: name the provider.>` |
| What about my voice? | If cloud speech is turned on, your audio goes to a speech provider. That provider is **outside** the model route's retention checks and has its own terms. `<Operator: say whether cloud speech is on, which provider, and its retention terms.>` |
| What about Telegram? | Telegram messages are **not end-to-end encrypted** for these chats, they pass through Telegram's servers, and Telegram is not part of the private network. Do not send sensitive information over it. |
| Is sensitive content kept off the cloud? | **Not by automatic detection.** The starter refuses unknown/private/personal-data flags and has no local model route. A trusted adapter must explicitly approve the complete context before cloud processing. If the operator blindly approves sensitive content, it can still leave the host. Ask how that decision is made. `<Operator: describe what your system actually does, and what you ask members not to say to it.>` |
| Can my phone reach the operator's computers? | Network rules (ACLs) on the private network are meant to limit your device to the assistant's service. That limits network reach only. It does not stop the operator from seeing your data, and it depends on the operator writing and testing the rules. `<Operator: confirm.>` |
| What can the network administrator see? | Network administrators can generally see device names and connection status. `<Operator: confirm what you can see and log.>` |
| Group rooms and listening | `<Operator: state whether this exists. If it does not, say so.>` Nothing should record or share your speech or messages with other members unless you separately opt in. |
| Can I leave, and can I delete my data? | You can stop using it any time, and the operator can revoke your access. Deleting your data, including from backups, **is a policy the operator has to define.** `<Operator: write your answer here: what is deleted, how fast, and what remains in backups and for how long.>` |

---

## If something goes wrong

`<Operator: how a member reports a problem, and what you will do if you believe a member's data was exposed.>`
