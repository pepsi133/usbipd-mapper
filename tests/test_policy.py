"""``host.policy`` unit tests."""

from usbipd_mapper.host import policy

GUID = "d9e353d9-1234-4a5b-8c7d-0123456789ab"
POLICY_TEXT = (
    "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n"
    f"{GUID}  Allow  AutoBind  3-3  -\n"
)


def test_add_args_uses_busid_and_autobind():
    assert policy.add_args("3-3") == [
        "policy",
        "add",
        "--effect",
        "Allow",
        "--operation",
        "AutoBind",
        "--busid",
        "3-3",
    ]


def test_remove_args_uses_guid():
    assert policy.remove_args(GUID) == ["policy", "remove", "--guid", GUID]


def test_find_guid_matches_by_busid():
    assert policy.find_guid(POLICY_TEXT, "3-3", "10c4:ea60") == GUID


def test_find_guid_returns_none_when_no_rule_matches():
    assert policy.find_guid(POLICY_TEXT, "7-1", "046d:c539") is None


def test_find_guid_ignores_header_line():
    assert policy.find_guid("GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n", "3-3", "10c4:ea60") is None


# ------------------------------------------------------------- find_guid_matched

HW_GUID = "22222222-3333-4444-5555-666666666666"


def test_find_guid_prefers_busid_rule_over_hardware_id_rule_same_vid_pid():
    """A --hardware-id rule for the same VID:PID must not shadow the
    busid-specific rule this tool created."""
    text = (
        "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n"
        f"{HW_GUID}  Allow  AutoBind  -  10c4:ea60\n"
        f"{GUID}  Allow  AutoBind  3-3  -\n"
    )
    assert policy.find_guid(text, "3-3", "10c4:ea60") == GUID


def test_find_guid_matched_reports_vid_pid_fallback():
    text = f"GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n{HW_GUID}  Allow  AutoBind  -  10c4:ea60\n"
    guid, used_fallback = policy.find_guid_matched(text, "3-3", "10c4:ea60")
    assert guid == HW_GUID
    assert used_fallback is True


def test_find_guid_matched_no_fallback_when_busid_matches():
    guid, used_fallback = policy.find_guid_matched(POLICY_TEXT, "3-3", "10c4:ea60")
    assert guid == GUID
    assert used_fallback is False


# ---------------------------------------------------- rule scope: busid vs hardware-id

REAL_POLICY_TEXT = (
    "Policy rules:\n"
    "GUID                                  EFFECT  OPERATION  BUSID  VID:PID  \n"
    f"{GUID}  Allow   AutoBind   3-3             \n"
    f"{HW_GUID}  Allow   AutoBind          10c4:ea60\n"
    "\n"
)


def test_parse_tells_a_busid_rule_from_a_hardware_id_rule():
    """`usbipd` prints both in the same fixed-width table with the unused
    cell blank, so `line.split()` gives no positional clue -- only the
    token's shape does."""
    busid_rule, hw_rule = policy.parse(REAL_POLICY_TEXT)
    assert (busid_rule.guid, busid_rule.busid, busid_rule.vid_pid) == (GUID, "3-3", None)
    assert (hw_rule.guid, hw_rule.busid, hw_rule.vid_pid) == (HW_GUID, None, "10c4:ea60")


def test_parse_skips_the_header_and_the_trailing_blank_line():
    assert len(policy.parse(REAL_POLICY_TEXT)) == 2


def test_rule_for_guid_is_case_insensitive():
    """`usbipd` prints lowercase; a GUID recorded in state.json came from
    the same output, but a hand-edited one may not have."""
    assert policy.rule_for_guid(REAL_POLICY_TEXT, GUID.upper()).busid == "3-3"


def test_rule_for_guid_returns_none_for_a_rule_that_is_gone():
    """What a `policy_guid` still in state.json looks like after someone
    removed the rule outside this tool."""
    assert policy.rule_for_guid(REAL_POLICY_TEXT, "00000000-0000-0000-0000-000000000000") is None
    assert policy.rule_for_guid(REAL_POLICY_TEXT, None) is None
