# HDlivecam for Home Assistant

[Español](README.es.md)

Local integration for the cheap Wi-Fi cameras that use the **HDlivecam** app (Huiyun / Hemeng
platform). No cloud, no extra containers: Home Assistant talks to the camera on your network and
serves its video as a normal **RTSP** stream for Frigate, go2rtc, VLC or the Home Assistant camera card.

Tested with a YGT T730 (firmware `YGT.HYW_T730_5-v230515.1717`). Other cameras of the same app
probably work: please open an issue with what you find.

## What you get

- **Live view** (`camera` entity) and an RTSP server: `rtsp://<Home Assistant IP>:8564/cam`
  (H.264 1920×1080 or 640×360, with the camera microphone as G.711).
  The camera is only asked for video while somebody is watching.
- **Sensors**: battery, plugged in, SD card free/used/capacity, recording to SD, minutes without
  recording, last and oldest recording, days recorded, camera clock and its offset, Wi-Fi network
  and signal, IP, firmware.
- **Settings**:
  - *SD quality*: what the camera records to its card, HD 1920×1080 (about 15 GB a day) or VGA 640×360.
  - *Live audio*: microphone in the live stream on or off (the SD recordings are not affected).
  - *Set the time*: the camera loses the time on every power cut and, without Internet, never gets
    it back. The *Clock wrong* sensor turns on when it is more than 2 minutes off.
  - *Number on image* + *Show number on image*: see below.
- **Automatic discovery**: Home Assistant finds the camera on your network.
  If it changes its IP address, the integration finds it again.

### Number on the image

These cameras draw the date and time on the video and their firmware cannot draw any other text.
So the integration can show a number **where the time is**: write it in *Number on image*
(`HH:MM`, from `00:00` to `23:59`, for example a temperature `21:05`) and turn on
*Show number on image*. The camera clock is set to that value every 20 seconds, so the hours and
minutes stay still and only the seconds move.

While it is on, the camera clock is wrong, and so is the time stamped on the recordings of its SD
card (Frigate and Home Assistant keep their own time). Home Assistant shows a warning in
*Settings → Repairs*. Turning it off puts the real time back.

## Camera on your Wi-Fi

The camera has to be on your Wi-Fi (2.4 GHz) first. Use the HDlivecam app, or
[HDlivecam Wi-Fi](https://github.com/rubenups/hdlivecam-provision): a small Android app that does it
100 % locally, without the manufacturer's app or any account — handy after a reset or a Wi-Fi change.

If your router blocks the camera's Internet access, unblock it while you set up the Wi-Fi: a freshly
reset camera needs to reach the Internet once to settle on your network. Then you can block it again;
the integration works without Internet.

## Installation

### HACS

1. HACS → ⋮ → *Custom repositories* → `https://github.com/rubenups/hdlivecam-ha`, type *Integration*.
2. Download *HDlivecam* and restart Home Assistant.

### Manual

Copy `custom_components/hdlivecam` into the `custom_components` folder of your Home Assistant
configuration and restart.

## The owner code

**You usually don't need this.** With no Internet, the camera accepts the integration on its own,
so setup finishes without asking for anything. You only need the owner code if your camera still has
Internet access, because then it checks the owner against the manufacturer's cloud.

The app sends the camera a short code (16 characters) each time it connects. The code does not
expire (only if you pair the camera again), and it travels in clear on your local network, so you
can get it once from a capture of your phone:

1. On the Android phone with the HDlivecam app, install
   [PCAPdroid](https://play.google.com/store/apps/details?id=com.emanuelef.remote_capture) (no root needed).
2. In PCAPdroid choose *Target apps* → HDlivecam, and dump to a *PCAP file*. Start the capture.
3. Open the camera live view in the HDlivecam app for a few seconds (the phone must be on the same
   network as the camera). Stop the capture.
4. Copy the `.pcap` to a computer with Python 3 and run:

   ```
   python tools/hdlivecam_code.py PCAPdroid_xxx.pcap
   ```

   It prints the camera id and the **owner code** (and the two ids, usually not needed).

Keep the code private: with it, anyone on your network can watch the camera.

## Set up

*Settings → Devices & services*: the camera appears as discovered (or *Add integration →
HDlivecam*, which searches your network). Choose it — with no Internet it connects on its own. Only
a camera that still has Internet asks for the owner code (see below).

Options (*Configure*): how often the camera is read (5 minutes), the RTSP server (on/off, port,
user and password), and the live stream (main 1920×1080 or substream 640×360).

## Frigate

Use the RTSP server of the integration (if you set a user and password in the options, add
`user:password@` to the address). In Frigate's `config.yml`:

```yaml
go2rtc:
  streams:
    hdlivecam:
      - rtsp://HOME_ASSISTANT_IP:8564/cam            # the integration
      - "ffmpeg:hdlivecam#audio=aac"                  # AAC copy of the audio for the browser

cameras:
  hdlivecam:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/hdlivecam       # through go2rtc: one stream from Home Assistant
          input_args: preset-rtsp-restream
          roles:
            - detect
            - record
      output_args:
        record: preset-record-generic-audio-aac       # G.711 -> AAC (MP4 does not take G.711)
    detect:
      enabled: true
      width: 1280
      height: 720
      fps: 5
    motion:
      mask:
        camera_date:                                  # the date and time drawn by the camera
          friendly_name: Camera date
          enabled: true
          coordinates: 0,0,0.28,0,0.28,0.11,0,0.11
    record:
      enabled: true
```

- Before Frigate 0.18 a mask is just its coordinates: `mask: 0,0,0.28,0,0.28,0.11,0,0.11`.
- The mask matters: the time drawn on the image changes every second and Frigate would take it as motion.
- If Frigate's CPU is short, choose the substream in the options of the integration.
- Frigate's go2rtc keeps the stream open all the time, so the camera is always streaming to Home
  Assistant; the sensors are read through the same session.
- Startup warnings like `aac: Too many bits ... clamping` or `Non-monotonic DTS` are harmless.

## Safety

The integration only sends these commands to the camera: read its configuration, SD card,
network, clock, calendar and timeline of recordings; set the clock; set the SD recording quality;
and ask for the live stream. Commands of this protocol that format the SD card or reboot the
camera are refused by the code (`hemeng/protocol.py`, `ALLOWED_COMMANDS`).

## Limits

- No pan/tilt, no motion events from the camera, no SD playback (yet).
- The camera accepts only a few sessions at a time. With the app open on the phone and Home
  Assistant streaming, a third client may be refused for a moment.
- Wi-Fi setup is not done here: see [Camera on your Wi-Fi](#camera-on-your-wi-fi).

## Disclaimer

Not affiliated with Huiyun, Hemeng or the HDlivecam app. The local protocol was worked out from the
traffic between the camera and its app, only to use your own camera without the cloud. Use it at
your own risk.

## License

MIT
