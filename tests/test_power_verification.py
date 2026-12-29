"""Exercise command verification with real asyncio tasks and simulated gateway replies."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.connectlife import coordinator as module


@pytest.fixture
def power():
    c = module.ConnectLifeCoordinator.__new__(module.ConnectLifeCoordinator)
    c._power_lock = asyncio.Lock()
    c._power_tasks = {}
    c._commanded = {}
    c.hass = MagicMock()
    c.config_entry = SimpleNamespace(async_create_background_task=lambda h, coro, name: asyncio.create_task(coro))
    c.data = {"a": SimpleNamespace(device_id="a", device_type_code="009", device_feature_code="104",
                                   puid="p", offline_state=1, status_list={})}
    c.api = AsyncMock()
    c.async_update_listeners = MagicMock()
    c.apply_push_status = MagicMock()
    with patch.object(module, "persistent_notification") as notice, patch.object(module, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": AsyncMock()})):
        yield c, notice


def reply(value, online=1):
    return [{"deviceId": "a", "offlineState": online, "statusList": {"t_power": value}}]


@pytest.mark.parametrize("target", [0, 1])
@pytest.mark.parametrize("misses", [0, 1, 2, 3])
async def test_confirmation(power, target, misses):
    c, notice = power
    c.api.get_appliances_json.side_effect = [reply(1-target)] * misses + [reply(str(target))]
    await c.async_update_device("a", {"t_power": target, "temp": 24}, {"t_power": target})
    await c._power_tasks["a"]
    assert c.api.update_appliance.await_count == 1 + min(2, misses)
    for call in c.api.update_appliance.await_args_list[1:]:
        assert call.args == ("p", {"t_power": str(target)})
    assert notice.async_create.called == (misses == 3)
    assert notice.async_dismiss.called == (misses < 3)
    c.apply_push_status.assert_called_with("p", {"t_power": str(1-target if misses == 3 else target)})


async def test_unknown_never_replays(power):
    c, notice = power
    c.api.get_appliances_json.side_effect = [TimeoutError(), [{"deviceId":"a", "offlineState":1}], reply(1, 0)]
    await c.async_update_device("a", {"t_power": 0}, {"t_power": 0})
    await c._power_tasks["a"]
    c.api.update_appliance.assert_awaited_once()
    notice.async_create.assert_called_once()


async def test_new_command_supersedes_pending_read(power):
    c, notice = power
    started = asyncio.Event()

    async def read():
        started.set()
        await asyncio.Event().wait()

    c.api.get_appliances_json.side_effect = read
    await c.async_update_device("a", {"t_power": 1}, {"t_power": 1})
    first = c._power_tasks["a"]
    await started.wait()
    c.api.get_appliances_json.side_effect = [reply(0)]
    await c.async_update_device("a", {"t_power": 0}, {"t_power": 0})
    await c._power_tasks["a"]
    assert first.cancelled()
    assert c.api.update_appliance.await_count == 2
    notice.async_create.assert_not_called()


async def test_other_model(power):
    c, _ = power
    c.data["a"].device_feature_code = "128"
    await c.async_update_device("a", {"t_power": 1}, {"t_power": 1})
    assert not c._power_tasks


async def test_malformed_and_transport_errors(power):
    c, notice = power
    c.api.get_appliances_json.side_effect = [
        [None], [{"deviceId": "a", "offlineState": 1, "statusList": ["invalid"]}], module.ClientError(),
    ]
    await c.async_update_device("a", {"t_power": 1}, {"t_power": 1})
    await c._power_tasks["a"]
    c.api.update_appliance.assert_awaited_once()
    notice.async_create.assert_called_once()
