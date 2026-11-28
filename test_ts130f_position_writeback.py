"""Exercise the quirk using synthetic Zigbee frames and the ZHA registry."""

import asyncio
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from zigpy.device import Device
from zigpy.types import EUI64
from zigpy.zcl import foundation
import zhaquirks

try:
    from zha.quirks import DEVICE_REGISTRY
except ModuleNotFoundError:
    from zigpy.quirks import DEVICE_REGISTRY

TARGET = "00:00:00:00:00:00:00:01"
OTHER = "00:00:00:00:00:00:00:02"
SOURCE = Path(__file__).with_name("ts130f_position_writeback.py")


def make_device(address, manufacturer="_TZ3210_ol1uhvza"):
    device = Device(MagicMock(), EUI64.convert(address), 0x1234)
    device.manufacturer = manufacturer
    device.model = "TS130F"
    endpoint = device.add_endpoint(1)
    endpoint.profile_id = 0x0104
    endpoint.device_type = 0x0202
    for cluster_id in (0x0000, 0x0004, 0x0005, 0x0102):
        endpoint.add_input_cluster(cluster_id)
    for cluster_id in (0x000A, 0x0019):
        endpoint.add_output_cluster(cluster_id)
    endpoint = device.add_endpoint(242)
    endpoint.profile_id = 0xA1E0
    endpoint.device_type = 0x0061
    endpoint.add_output_cluster(0x0021)
    if hasattr(DEVICE_REGISTRY, "resolve"):
        return DEVICE_REGISTRY.resolve(device)
    return DEVICE_REGISTRY.get_device(device)


def report(cluster, *, motor=None, position=None):
    data = bytes((0x08, 0x01, 0x0A))
    if motor is not None:
        data += bytes((0x00, 0xF0, 0x30, motor))
    if position is not None:
        data += bytes((0x08, 0x00, 0x20, position))
    header, args = cluster.deserialize(data)
    cluster.handle_cluster_general_request(header, args)


class TestPositionWriteback(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        source = SOURCE.read_text(encoding="utf-8").replace(
            "DEVICE_IEEE_ADDRESSES: tuple[str, ...] = ()",
            f"DEVICE_IEEE_ADDRESSES: tuple[str, ...] = ({TARGET!r},)",
        )
        (Path(scratch.name) / SOURCE.name).write_text(source, encoding="utf-8")
        zhaquirks.setup(scratch.name)
        cls.quirk = next(
            module
            for name, module in sys.modules.items()
            if name.endswith(SOURCE.stem) and hasattr(module, "TS130FPositionCluster")
        )

    def setUp(self):
        self.cluster = make_device(TARGET).endpoints[1].window_covering
        self.cluster.send_default_rsp = MagicMock()
        written = foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)
        self.cluster.write_attributes = AsyncMock(return_value=[[written]])
        self.cluster.read_attributes = AsyncMock(return_value=({}, {}))
        delay = patch.object(self.quirk, "STOP_SETTLE_SECONDS", 0.01)
        delay.start()
        self.addCleanup(delay.stop)

    def test_matches_only_configured_address_and_variant(self):
        self.assertIs(type(self.cluster), self.quirk.TS130FPositionCluster)
        other = make_device(OTHER).endpoints[1].window_covering
        self.assertIs(type(other), self.quirk.TuyaCoveringCluster)
        other_variant = make_device(TARGET, "_TZ3210_dwytrmda").endpoints[1].window_covering
        self.assertNotIsInstance(other_variant, self.quirk.TS130FPositionCluster)

    def test_late_step_uses_cached_travel_time(self):
        self.quirk.STOP_SETTLE_SECONDS = 1.0
        self.assertEqual(self.cluster._max_final_step(), 7)
        self.cluster._update_attribute(self.quirk.CALIBRATION_TIME, 170)
        self.assertEqual(self.cluster._max_final_step(), 7)
        self.cluster._update_attribute(self.quirk.CALIBRATION_TIME, 100)
        self.assertEqual(self.cluster._max_final_step(), 11)

    async def test_saves_final_report_despite_subsequent_stale_read(self):
        report(self.cluster, motor=self.quirk.CLOSING, position=77)
        report(self.cluster, position=71)
        report(self.cluster, motor=self.quirk.STOPPED)
        report(self.cluster, position=69)
        report(self.cluster, position=100)
        self.cluster._update_attribute(self.quirk.POSITION, 100)

        await asyncio.sleep(0.035)
        self.cluster.write_attributes.assert_awaited_once_with(
            {self.quirk.POSITION: 69}, update_cache=False
        )
        self.cluster.read_attributes.assert_awaited_once_with(
            [self.quirk.POSITION], allow_cache=False
        )

    async def test_stop_with_stale_position_keeps_last_movement_report(self):
        report(self.cluster, motor=self.quirk.CLOSING, position=83)
        report(self.cluster, position=77)
        report(self.cluster, motor=self.quirk.STOPPED, position=100)

        await asyncio.sleep(0.035)
        self.cluster.write_attributes.assert_awaited_once_with(
            {self.quirk.POSITION: 77}, update_cache=False
        )

    async def test_stationary_and_duplicate_stop_do_not_schedule_write(self):
        report(self.cluster, motor=self.quirk.STOPPED, position=100)
        report(self.cluster, position=48)
        report(self.cluster, motor=self.quirk.STOPPED)
        await asyncio.sleep(0.035)
        self.cluster.write_attributes.assert_not_awaited()

    async def test_new_movement_cancels_pending_write(self):
        report(self.cluster, motor=self.quirk.CLOSING, position=69)
        report(self.cluster, motor=self.quirk.STOPPED)
        report(self.cluster, motor=self.quirk.OPENING, position=72)
        await asyncio.sleep(0.035)
        self.cluster.write_attributes.assert_not_awaited()

        report(self.cluster, motor=self.quirk.STOPPED, position=75)
        await asyncio.sleep(0.035)
        self.cluster.write_attributes.assert_awaited_once_with(
            {self.quirk.POSITION: 75}, update_cache=False
        )

    async def test_concurrent_and_immediately_repeated_targets_share_one_send(self):
        command = self.quirk.POSITION_COMMAND
        response = (command, foundation.Status.SUCCESS)
        started = asyncio.Event()
        release = asyncio.Event()

        async def transmit(*args, **kwargs):
            started.set()
            await release.wait()
            return response

        with patch.object(
            self.quirk.TuyaCoveringCluster, "command", new=AsyncMock(side_effect=transmit)
        ) as send:
            first = asyncio.create_task(self.cluster.command(command, 80))
            await asyncio.wait_for(started.wait(), timeout=1)
            second = asyncio.create_task(self.cluster.command(command, 80))
            await asyncio.sleep(0)
            release.set()
            self.assertEqual(await asyncio.gather(first, second), [response, response])
            self.assertEqual(await self.cluster.command(command, 80), response)
            send.assert_awaited_once_with(command, 80)

    async def test_different_targets_stop_and_endpoints_are_sent(self):
        command = self.quirk.POSITION_COMMAND
        stop = self.quirk.TuyaCoveringCluster.ServerCommandDefs.stop.id
        response = (command, foundation.Status.SUCCESS)
        with patch.object(
            self.quirk.TuyaCoveringCluster, "command", new=AsyncMock(return_value=response)
        ) as send:
            await self.cluster.command(command, 80)
            await self.cluster.command(command, 50)
            await self.cluster.command(stop)
            await self.cluster.command(command, 50)
            await self.cluster.command(command, 0)
            await self.cluster.command(command, 0)
            self.assertEqual(
                [call.args for call in send.await_args_list],
                [
                    (command, 80),
                    (command, 50),
                    (stop,),
                    (command, 50),
                    (command, 0),
                    (command, 0),
                ],
            )

    async def test_target_after_duplicate_window_is_sent(self):
        command = self.quirk.POSITION_COMMAND
        response = (command, foundation.Status.SUCCESS)
        with patch.object(
            self.quirk.TuyaCoveringCluster, "command", new=AsyncMock(return_value=response)
        ) as send:
            await self.cluster.command(command, 80)
            with patch.object(self.quirk, "DUPLICATE_POSITION_SECONDS", 0):
                await self.cluster.command(command, 80)
            self.assertEqual(send.await_count, 2)

    async def test_failed_target_can_be_retried(self):
        command = self.quirk.POSITION_COMMAND
        failure = (command, foundation.Status.FAILURE)
        success = (command, foundation.Status.SUCCESS)
        with patch.object(
            self.quirk.TuyaCoveringCluster,
            "command",
            new=AsyncMock(side_effect=[failure, success]),
        ) as send:
            self.assertEqual(await self.cluster.command(command, 80), failure)
            self.assertEqual(await self.cluster.command(command, 80), success)
            self.assertEqual(send.await_count, 2)


if __name__ == "__main__":
    unittest.main()
