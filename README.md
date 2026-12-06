# hass-smartvideohub
Home Assistant integration for the Blackmagic Smart Videohub

Blackmagic provide an API to allow control of their video switches over TCP. This asynchronous interface will update Home Assistant if any changes are made on the device directly or elsewhere.

It works well with the [Universal Media Player](https://home-assistant.io/components/media_player.universal/) as you could power TVs/projectors on or off then point the source and source select options at the outputs created by this platform to be able to select the source. 

### Streaming devices

Web Presenter and Streaming Encoder models, including Streaming Encoder 4K,
expose streaming, platform, quality, video mode, stream key and reboot controls.
Configure the encoder host and port through the integration configuration flow
(port 9977 for the tested Streaming Encoder 4K firmware 4.2.3 / protocol 1.2).
These devices do not expose VideoHub routing outputs.

### Connection recovery

After a disconnect, the client retries every 30 seconds, with a 10-second
connection timeout, until the device returns. Controls stay unavailable until
the device sends its complete prelude, then refresh from that state.
A heartbeat every 30 seconds detects silent connections; if no data arrives
within 10 seconds, the connection is closed and retried. Both ACK and NAK
responses prove that the connection is alive. Unloading the integration cancels
pending retries and heartbeat tasks.

### Usage

To use Smart Video Hub in your installation:
1. Download the pyvideohub.py file and save to custom_components folder in your configuration directory
2. Create a subdirectory inside custom_components called media_player
3. Download the smartvideohub.py file and save to the custom_components/media_player directory
4. Add the following to the configuration file

```yaml
media_player
  - platform: smartvideohub
    host: 192.168.2.10
    port: 9990
    name: Videohub
```

Configuration variables:
- **host** (*Required*): IP address of the Blackmagic Smart Videohub
- **port** (*Required*): Default to 9990
- **name** (*Required*): This will be used to prefix the output names in Home Assistant
- **hide_default_inputs** (Optional): Set to True to hide inputs which have not been renamed from the default

Supported features:
- Source select
- Source list
