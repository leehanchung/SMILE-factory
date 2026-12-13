"""Guild allowlist markers must survive both stored formats and future updates."""

from unittest.mock import AsyncMock, MagicMock, call

import modal
import pytest

from delulu_discord.repo_allowlist import RepoAllowlist, _iter_entries
from delulu_discord.repo_config import RepoConfig


def test_owner_cutover_opens_only_fresh_binding_and_allowlist_stores(monkeypatch):
    lookup = MagicMock()
    monkeypatch.setattr(modal.Dict, "from_name", lookup)
    RepoConfig()
    RepoAllowlist()
    assert lookup.call_args_list == [
        call("discord-orchestrator-owner-v1-repo-config", create_if_missing=True),
        call("discord-orchestrator-owner-v1-allowlist", create_if_missing=True),
    ]


@pytest.mark.parametrize(
    "shape",
    [
        None,
        42,
        "bad",
        ["alice/old"],
        {"alice/repo": {}},
        {"alice/repo": "unknown"},
        {"alice/repo": {"visibility": None}},
        {"../bad": "public"},
    ],
)
def test_missing_or_unrecognized_markers_grant_no_access(shape):
    assert _iter_entries(shape) == []


def test_both_known_formats_preserve_visibility():
    assert dict(
        _iter_entries(
            {
                "alice/api": {"visibility": "public"},
                "alice/one": {"visibility": "private"},
                "alice/two": "private",
                "alice/three": "public",
            }
        )
    ) == {
        "alice/api": "public",
        "alice/one": "private",
        "alice/two": "private",
        "alice/three": "public",
    }


async def test_mutations_preserve_private_and_unvalidated_records():
    allowlist = RepoAllowlist.__new__(RepoAllowlist)
    store = allowlist._dict = MagicMock()
    store.get.aio = AsyncMock(return_value=["alice/old"])
    store.put.aio = AsyncMock()
    await allowlist.add(5, "alice/private", visibility="private")
    store.get.aio.return_value = store.put.aio.call_args.args[1]
    assert "alice/old" in store.get.aio.return_value
    assert await allowlist.get_visibility(5, "alice/old") is None
    assert await allowlist.get_visibility(5, "alice/private") == "private"
    await allowlist.add(5, "alice/old", visibility="public")
    store.get.aio.return_value = store.put.aio.call_args.args[1]
    assert await allowlist.get_visibility(5, "alice/old") == "public"
    await allowlist.remove(5, "alice/old")
    store.get.aio.return_value = store.put.aio.call_args.args[1]
    assert await allowlist.get_visibility(5, "alice/old") is None
    assert await allowlist.get_visibility(5, "alice/private") == "private"
