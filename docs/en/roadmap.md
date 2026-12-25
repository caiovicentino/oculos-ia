# Roadmap and known pending items

**English** · [Português](../roadmap.md)

What already works is described in `README.en.md` and `docs/en/architecture.md`. Below is what is still missing to move from the bench prototype to a usable wearable.

## Short term (rounding off the bench prototype)

- [ ] **Align the camera** with the sonar axis and forward (it is currently ~90° off and upside down; the hub rotates 180°).
- [ ] **Lighting / white balance** for the OV5640: images come out dark and purplish in low light; test exposure/gain in firmware or add an auxiliary LED.
- [ ] **Secure the wires** of the HC-SR04 and camera (tape/hot glue), keep Trig away from the Echo divider, and solder the divider (100 µF at 5 V, 100 nF from GPIO47 node to GND).
- [ ] **Acoustic test on the phone**: `/phone` page on the iPhone over Bluetooth, with ambient noise.
- [ ] **Retry after quota/limit**: when the agent refuses (HTTP 429) the hub already speaks the unavailable message; add a "try again" button on the page.

## Medium term (wearable)

- [ ] **Onboard voice on the glasses:** MAX98357A + oval speaker on the frame (Phase 0 firmware already plays PCM over I2S; the bench firmware has no I2S yet). The ESP32-S3 is BLE-only (no A2DP): options are the amplifier or a separate Bluetooth module.
- [ ] **On-glasses microphone:** MAX9814 or an I2S microphone; today listening uses the computer or phone microphone. `VoiceListener` already accepts another PCM source (`--voice-input`), so it plugs in without redoing the flow.
- [ ] **Battery and strain relief:** power bank/LiPo with charger, power switch, cable strain relief; measure battery life and consumption.
- [ ] **3D-printed mount** to hold sensor + camera + board on the orange frame (measurements to be taken).
- [ ] **Wi-Fi on the board:** the hub already accepts `POST /event` and `POST /snapshot` (JPEG); the firmware still needs to send over Wi-Fi (and keep SSID/password out of the code).

## Long term (intelligence)

- [ ] **Where the AI runs:** today the agent is external (cloud, ~15–25 s). Options: a local vision/LLM model on the computer or on the board (lower latency, privacy, works offline).
- [ ] **More robust vision:** replace the `--vision-gate` heuristic (Apple Vision, weak: confuses ceiling + arm) with a VLM or obstacle detector; use the camera as the main engine ("what is it") and the sonar as the distance assessor ("how far").
- [ ] **Assisted navigation mode:** speak only when something relevant changes (new obstacle, closer, side change), with a short history.
- [ ] **Text reading and place recognition** (OCR / scene description) through the agent.
- [ ] **Accessibility:** wake word or arm button, command confirmation, volume adaptive to noise, more natural voices and adjustable speed.
- [ ] **Privacy:** physical pause button, camera/microphone active indicators, photo and audio retention policy.

## Ideas already discarded or postponed

- Phone as the glasses camera: it does not point where the user looks and is heavy to attach.
- Driving a speaker straight from a GPIO: the pin cannot supply current and may be damaged.
- A2DP on ESP32-S3: the radio is BLE only.
