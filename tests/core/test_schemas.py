from droploop.core import tool_schemas, tools


def test_declarations_match_tools():
    assert set(tool_schemas.TOOL_NAMES) == {"mark_delivered", "post_cash", "book_reattempt",
                                            "cancel_order"}
    for d in tool_schemas.DECLARATIONS:
        assert callable(getattr(tools, d["name"]))
        assert "read" in d["description"].lower() and "back" in d["description"].lower()
        props = d["parameters"]["properties"]
        assert "actor" not in props and "session_id" not in props
        assert set(d["parameters"]["required"]) <= set(props)
        assert d["parameters"]["type"] == "OBJECT"


def test_post_cash_tells_model_to_read_amount_back():
    d = next(d for d in tool_schemas.DECLARATIONS if d["name"] == "post_cash")
    assert "amount" in d["description"].lower()
    assert d["parameters"]["properties"]["amount_inr"]["type"] == "INTEGER"


def test_flat_spell_rule_in_every_read_back_surface():
    from droploop.core.tool_schemas import DECLARATIONS, FLAT_SPELL_RULE
    assert "E, two two" in FLAT_SPELL_RULE and "E, baaees" in FLAT_SPELL_RULE  # English + Hinglish
    for d in DECLARATIONS:
        assert FLAT_SPELL_RULE in d["description"], d["name"]
