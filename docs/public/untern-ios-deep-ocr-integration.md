# Untern OCR — Deep Integration on iOS
> **Public product and technical proposal** · 30 Nov 2026 · Draft for discussion, not a shipped feature.

## Product thesis

People receive screenshots, invoices, contact details, tables and documents in **Zalo, Messenger and Photos**. They want to **copy the text while staying in the same workflow**. The current import → OCR → copy → return-to-chat loop is too slow.

**North star:** one gesture → recognize the relevant text on the visible screen → clipboard → paste; optional one-tap **Insert** through Untern Keyboard.

This is not a pitch for yet another OCR scanner. Apple Live Text already handles ordinary text in supported surfaces. Untern must earn its place through Vietnamese recognition, document understanding, region selection, structured output and low-friction interactions.

## Three entry points

| Entry point | Flow | Role |
|---|---|---|
| **Quick OCR** (MVP) | Back Tap / Action Button → Screenshot → Untern OCR App Intent → Clipboard | Default; no Share Sheet |
| **Untern Keyboard** (optional) | Tap “Insert Latest OCR” in the current text field | Output, not screen capture |
| **Live OCR** (research) | User starts an authorized full-screen capture session → OCR frame **on demand** → copy / insert | Power users, potentially iOS 27+ |
| Share Extension | Image → Share → Untern OCR → Copy | Fallback only |

## User journeys

### A. Zalo/Messenger photo → copy text

1. User opens an image with Vietnamese text.
2. User double-taps the iPhone back, or uses the Action Button.
3. A Shortcut obtains a screenshot and passes it to Untern's `RecognizeImageIntent(image)`.
4. Untern identifies **image content**, not surrounding status bars, chat bubbles or app chrome; recognizes text locally.
5. It copies a confident text block to clipboard. If multiple candidate blocks exist, offer a clear **Select Text** fallback instead of silently copying unrelated content.
6. User pastes in the original app. If Untern Keyboard is already active, “Insert Latest OCR” can place it directly into the input field.

**Shortcut-only prototype, before building Untern:** `Take Screenshot → Extract Text from Image → Copy to Clipboard`. Assign it manually to Back Tap. This prototype OCRs the **whole screenshot** and has no selection step, so it does **not** solve region selection yet and is not safe for real use with account, payment or other sensitive content: test it only on non-sensitive screenshots. iPhone screenshots can be saved to the photo library by default, so the prototype must also verify whether the capture is retained and, if so, add a delete step (with its permission and confirmation prompts) and also clear it from Recently Deleted, or treat the capture as stored. App switching, screenshot availability and permission prompts must be tested on real iPhones.

### B. Photos

For plain text: use Apple Live Text. Untern matters for complex Vietnamese document layouts, tables, reading order, Markdown/JSON and task-specific actions. Avoid duplicating native functionality without measurable value.

### C. Live OCR session (research only)

The user explicitly starts screen sharing/capture with Apple's system picker, switches to Zalo/Messenger and calls OCR on demand. Untern processes the most recent **authorized** frame in memory, returns text, and discards frames when the session ends. It must not continuously save the screen or silently record private content.

```mermaid
flowchart TD
  S["Zalo / Messenger / Photos"] --> T["Back Tap / Action Button"]
  T --> SS["Shortcut: Take Screenshot"]
  SS --> I["RecognizeImageIntent(image)"]
  I --> P["Detect region + OCR + reading order"]
  P --> R{"Single confident block?"}
  R -->|yes| C["Copy to clipboard"]
  R -->|no| U["Select relevant block"]
  U --> C
  C --> Z["Paste in original app"]
  C --> A["Shared last-result (App Group, TTL)"]
  A --> K["Untern Keyboard: Insert Text"]
```

## Technical architecture

```text
iOS App
├─ Onboarding
│  ├─ Install prepared Shortcut
│  ├─ Guide manual Back Tap assignment
│  └─ Enable custom keyboard (optional)
├─ App Intents
│  └─ RecognizeImageIntent(image) → text blocks / primary text
├─ Capture adapters
│  ├─ Shortcut screenshot
│  ├─ Share extension (fallback)
│  └─ ScreenCaptureKit authorized session (R&D)
├─ On-device OCR engine
│  ├─ Preprocessing + region detection
│  ├─ Text recognition (Vietnamese-first)
│  └─ Reading order / tables / structured parsing
├─ Result store
│  └─ Latest OCR result with short TTL (App Group, if appropriate)
└─ Keyboard extension
   └─ Preview / insertText / clear
```

**Keyboard constraint:** a third-party keyboard can insert into supported text fields through `UITextDocumentProxy.insertText`. It **cannot simply see the Zalo photo above it** or act as an unrestricted screenshot provider. A shared data container is not a magic live IPC channel. Respect App Review keyboard rules and offer useful keyboard behavior without broad permissions.

**Back Tap constraint:** the user must assign a Shortcut in iOS Settings; the app cannot silently configure Back Tap or install itself as the current keyboard.

**Live capture constraint:** Apple's new ScreenCaptureKit documentation describes a full-display picker and screen capture on iOS 27+, including a supported background-capable capture pattern. This **does not prove** seamless keyboard-to-capture IPC, cross-app overlays or unrestricted background recording. Confirm on hardware, including privacy indicators, consent flow, lifetime of the session, battery and App Review.

**No arbitrary overlay:** an ordinary third-party iOS app cannot simply inject an OCR bubble or highlight boxes into Zalo/Messenger UI. A selection UI must run inside an authorized context, such as Untern's interface, a Shortcut workflow or a system-managed surface.

## Onboarding: one-time setup, not automatic system configuration

1. Install a prebuilt “Untern Quick OCR” Shortcut.
2. Go to **Settings → Accessibility → Touch → Back Tap → Double Tap**; select the Shortcut. Action Button or Control Center control is an alternative when available.
3. Optionally add Untern Keyboard in **Settings → General → Keyboard → Keyboards**.
4. Separately and explicitly start a Live OCR capture session when needed. Never treat onboarding consent as indefinite screen-recording permission.

## Roadmap & exit criteria

| Phase | Build | Validation |
|---|---|---|
| P0 | Screenshot → native Extract Text → clipboard | Works from Zalo, Messenger, Photos; log app switches, prompts, latency |
| P1 | Untern App Intent + local OCR | Compare OCR speed/accuracy with native on target iPhones |
| P2 | Smart region selection | Filters UI chrome and chooses correct picture/document text |
| P3 | Optional keyboard “Latest OCR → Insert” | Test input fields, secure fields, keyboard restrictions |
| R&D | iOS 27+ ScreenCaptureKit session | Validate consent, background capture, IPC, privacy, battery, review |

**Suggested targets (not measured results):** median trigger-to-clipboard <1.5s on a specified device; >95% successful copy on a defined test set; no persistent screenshot storage (verified that the captured screenshot was never saved to the photo library, or was permanently removed, including from Recently Deleted, where a deleted photo normally stays for 30 days); zero remote upload by default. Measure region accuracy separately from OCR text accuracy.

## Competitive position

- **Apple Live Text:** native, already excellent for ordinary text in supported iOS locations.
- **Circle to Search (Android):** benchmark for screen-level capture UX; benefits from system/partner privileges.
- **Third-party OCR apps:** frequently require importing an image or sharing it first.

**Potential differentiator:** reliable Vietnamese document parsing plus a nearly invisible workflow, not merely having OCR.

## Non-goals / risks

- No claim that third-party iOS apps can put floating buttons on any other app.
- No claim that screen share gives permanent or silent access.
- No promise that a Shortcut always stays on the same screen; test OS versions.
- No storing sensitive screenshots or uploading images by default.
- No auto-copy of payment/account details without clear user intent and selection safeguards.

## Official references

- [Apple ScreenCaptureKit — Capturing screen content on iOS](https://developer.apple.com/documentation/screencapturekit/capturing-screen-content-on-ios)
- [Apple ScreenCaptureKit](https://developer.apple.com/documentation/screencapturekit)
- [Apple Shortcuts User Guide](https://support.apple.com/guide/shortcuts/welcome/ios)
- [Apple Back Tap](https://support.apple.com/en-us/111772)
- [Apple App Intents](https://developer.apple.com/documentation/appintents)
- [Apple Control Widgets](https://developer.apple.com/documentation/widgetkit/controlwidget)
- [Apple Custom Keyboard Programming Guide](https://developer.apple.com/library/archive/documentation/General/Conceptual/ExtensibilityPG/CustomKeyboard.html)
- [Apple App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/)

---
*Public concept document. All architecture details and metrics are proposals, not verified Untern product capabilities. No private meeting contents, credentials or commercial arrangements are included.*
