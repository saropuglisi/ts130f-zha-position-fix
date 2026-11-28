# ZHA position writeback for the Tuya TS130F

Some `TS130F` modules identified as `_TZ3210_ol1uhvza` report a plausible lift position during movement, then return an old value when ZHA reads the position after the motor stops. For example, a partly open cover can jump to 100% without moving. [Home Assistant issue #142224](https://github.com/home-assistant/core/issues/142224)

This opt-in custom quirk records the position sent by the module, waits for its stop report, and writes the final raw value back to Zigbee attribute `0x0008`. It reuses ZHA's existing Tuya command handling. Configure the travel time separately for each cover.

On the tested firmware, a rapidly repeated intermediate target can make the cover travel farther than requested. Two requests for the same target within one second share one Zigbee transmission and response. A different target or an explicit stop can be sent immediately. [Related Zigbee2MQTT fix](https://github.com/Koenkk/zigbee-herdsman-converters/pull/13286)

## Install

1. In Home Assistant, open the affected device in the **Zigbee Home Automation** integration. Confirm the model is `TS130F` and the manufacturer is `_TZ3210_ol1uhvza`. Copy its IEEE address from **Zigbee info**.
2. Copy [`ts130f_position_writeback.py`](ts130f_position_writeback.py) to your Home Assistant custom quirks directory. Put the IEEE addresses of the affected modules in `DEVICE_IEEE_ADDRESSES` in that local copy. Keep the trailing comma when entering a single address, for example `("00:00:00:00:00:00:00:01",)` with your own device's address. The empty tuple leaves the quirk disabled.
3. If you are setting up a custom quirks directory, create `/config/zha_quirks` and add the following to `configuration.yaml`. If you already have a `zha:` section or a custom quirks directory, use that existing configuration.

   ```yaml
   zha:
     custom_quirks_path: /config/zha_quirks
   ```

4. Check the configuration and restart Home Assistant. Move the cover to an intermediate position, let it stop, then compare the dashboard position with a direct read of `current_position_lift_percentage` from cluster `0x0102`.

To remove the quirk, move the file out of your custom quirks directory and restart Home Assistant.

## Travel time

If the reported position steadily drifts during a full run, time the physical travel from one end to the other. The `calibration_time` attribute (`0xF003`) on this variant uses tenths of a second. A measured 17-second run corresponds to `170`. Configure the value measured for your own cover. [TS130F device reference](https://www.zigbee2mqtt.io/devices/TS130F.html)

## Verification

The original workaround was tested on one physical module with firmware `0x00000081` (129) using Home Assistant 2026.6.2. The device and Home Assistant both reported the same intermediate position immediately after a wall-button move and again after three minutes of inactivity. Support for other firmware revisions is unverified.

On the same module, Alexa via Emulated Hue sent two requests for 20% about 0.2 seconds apart. The cover closed fully while reporting 20%. After the workaround was installed, a repeat from 30% produced one ZHA position command and the cover stopped partly open with a 20% readback. The follow-up exercised the voice command end to end. The tests below isolate duplicate calls at the Zigbee cluster.

The [regression tests](test_ts130f_position_writeback.py) use synthetic Zigbee reports and command responses. They passed with ZHA 1.4.1 and zha-quirks 1.2.0, ZHA 2.4.3 and zha-quirks 2.4.1, and ZHA 2.5.1 and zha-quirks 2.5.0. Run them with `python -m unittest -v` in a Python environment with ZHA and zha-quirks installed.

Licensed under the [Apache License 2.0](LICENSE).
