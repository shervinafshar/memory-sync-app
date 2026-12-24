"""memory-sync: sync Kiro Crew memory between instances."""

__version__ = "0.4.4"  # keep equal to app.json "version"; tests/test_version.py checks

# The wire protocol between a hub and a spoke. The policy (also in README.md, "Versions"):
#
# * Both sides must speak the same PROTOCOL_VERSION. A sync with a peer on another version
#   stops before anything changes and the page tells the owner which side to upgrade.
# * Changes that an older side can ignore do NOT bump it: a new optional field in a
#   request or reply, or a new operation the hub treats as optional (as it does `end`:
#   an older spoke that lacks it just lets the session lease time out).
# * Bump it, by one, for any change an older side cannot safely ignore: a field whose
#   meaning changes, a required new field, a new operation the sync cannot do without,
#   a changed identity or hash scheme.
# * There is no negotiation and no support for two versions at once.
PROTOCOL_VERSION = 1

UPDATE_HINT = "git -C ~/.kiro/crew/app-git-checkouts/memory-sync-app-* pull && kirocrew app update memory-sync"


def incompatible_message(peer_protocol, peer_name: str = "the other instance", peer_tool_version=None) -> str:
    """Plain words for a peer on another protocol version, saying which side to upgrade."""
    seen = f"protocol {peer_protocol}" if peer_protocol is not None else "no protocol version (a much older Memory Sync)"
    if peer_tool_version:
        seen += f", Memory Sync {peer_tool_version}"
    older_peer = not isinstance(peer_protocol, int) or peer_protocol < PROTOCOL_VERSION
    who = f"on {peer_name}" if older_peer else "here"
    return (
        f"{peer_name} speaks {seen} and this instance speaks protocol {PROTOCOL_VERSION}. "
        f"Nothing was changed. Update Memory Sync {who} and run the sync again: {UPDATE_HINT}"
    )
