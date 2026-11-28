"""Keep the reported lift position on opt-in Tuya TS130F cover modules."""

import asyncio
import logging
import math

from zigpy.types import EUI64
from zigpy.zcl import foundation
from zhaquirks.tuya.ts130f import TuyaCoveringCluster

try:
    from zhaquirks.builder import QuirkBuilder
except ModuleNotFoundError as exc:
    if exc.name != "zhaquirks.builder":
        raise
    from zigpy.quirks.v2 import QuirkBuilder

_LOGGER = logging.getLogger(__name__)

MODEL = "TS130F"
MANUFACTURER = "_TZ3210_ol1uhvza"

# Add the IEEE addresses of the affected modules on this installation.
DEVICE_IEEE_ADDRESSES: tuple[str, ...] = ()

POSITION = TuyaCoveringCluster.AttributeDefs.current_position_lift_percentage.id
MOTOR_STATE = TuyaCoveringCluster.AttributeDefs.tuya_moving_state.id
CALIBRATION_TIME = TuyaCoveringCluster.AttributeDefs.calibration_time.id
OPENING = 0
STOPPED = 1
CLOSING = 2
STOP_SETTLE_SECONDS = 1.0
DEFAULT_FINAL_STEP = 7


class TS130FPositionCluster(TuyaCoveringCluster):
    """Write back a position reported while the motor was moving."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._direction = None
        self._reported_position = None
        self._settle_timer = None

    def handle_cluster_general_request(self, hdr, args, *, dst_addressing=None):
        """Track unsolicited reports independently of attribute reads."""
        if hdr.command_id == foundation.GeneralCommand.Report_Attributes:
            attributes = {attr.attrid: attr.value.value for attr in args.attribute_reports}
            self._track_report(attributes.get(MOTOR_STATE), attributes.get(POSITION))
        super().handle_cluster_general_request(hdr, args, dst_addressing=dst_addressing)

    def _track_report(self, motor_state, position):
        if motor_state in (OPENING, CLOSING):
            if self._direction != motor_state or self._settle_timer is not None:
                self._reported_position = None
            if self._settle_timer is not None:
                self._settle_timer.cancel()
                self._settle_timer = None
            self._direction = motor_state

        if self._direction is None:
            return

        if position is not None and 0 <= position <= 100:
            if self._settle_timer is None and motor_state != STOPPED:
                self._reported_position = position
            elif self._reported_position is not None:
                change = position - self._reported_position
                if self._direction == CLOSING:
                    change = -change
                if 0 <= change <= self._max_final_step():
                    self._reported_position = position

        if motor_state == STOPPED and self._settle_timer is None:
            # STOP and the final position can arrive in separate Zigbee frames.
            self._settle_timer = asyncio.get_running_loop().call_later(
                STOP_SETTLE_SECONDS, self._save_position_after_stop
            )

    def _max_final_step(self):
        duration_deciseconds = self.get(CALIBRATION_TIME)
        if not duration_deciseconds:
            return DEFAULT_FINAL_STEP
        points_per_second = 1000 / duration_deciseconds
        return math.ceil(points_per_second * STOP_SETTLE_SECONDS) + 1

    def _save_position_after_stop(self):
        position = self._reported_position
        self._settle_timer = None
        self._reported_position = None
        self._direction = None
        if position is not None:
            self.create_catching_task(self._write_position(position))

    async def _write_position(self, position):
        if self._direction is not None:
            return
        # The stock Tuya quirk inverts this value when updating the ZCL cache.
        result = await self.write_attributes({POSITION: position}, update_cache=False)
        status = result[0][0].status
        if status != foundation.Status.SUCCESS:
            _LOGGER.warning("TS130F rejected the lift position write: %s", status)
            return
        if self._direction is None:
            await self.read_attributes([POSITION], allow_cache=False)


def _matches(device):
    endpoint = device.endpoints.get(1)
    return (
        device.ieee in _ADDRESSES
        and endpoint is not None
        and TuyaCoveringCluster.cluster_id in endpoint.in_clusters
    )


_ADDRESSES = frozenset(EUI64.convert(address) for address in DEVICE_IEEE_ADDRESSES)

if _ADDRESSES:
    (
        QuirkBuilder(MANUFACTURER, MODEL)
        .filter(_matches)
        .replaces(TS130FPositionCluster)
        .add_to_registry()
    )
