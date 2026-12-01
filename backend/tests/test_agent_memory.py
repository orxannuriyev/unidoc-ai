"""ConversationStore: JSON files, list/get/delete, id validation, bounded turns."""
from __future__ import annotations

import pytest

from nexus.agent.memory import MAX_TURNS, ConversationStore


def test_crud_and_context(tmp_path):
    st = ConversationStore(root=tmp_path)
    st.append_turn("abc", {"question": "Why did L1 stop?", "entities": ["ProductionLine:L1"]})
    st.append_turn("abc", {"question": "and L2?", "entities": ["ProductionLine:L2"]})
    st.create("other")
    lst = st.list()
    assert {c["id"] for c in lst} == {"abc", "other"}
    conv = st.get("abc")
    assert conv["title"] == "Why did L1 stop?" and len(conv["turns"]) == 2
    assert st.last_turn("abc")["entities"] == ["ProductionLine:L2"]
    assert [t["question"] for t in st.context("abc", n=1)] == ["and L2?"]
    assert st.delete("abc") and st.get("abc") is None and not st.delete("abc")


@pytest.mark.parametrize("bad", ["../etc/passwd", "a/b", "", "x" * 65, "a b"])
def test_ids_cannot_escape_the_directory(tmp_path, bad):
    st = ConversationStore(root=tmp_path)
    with pytest.raises(ValueError):
        st.get(bad)


def test_turns_are_bounded(tmp_path):
    st = ConversationStore(root=tmp_path)
    for i in range(MAX_TURNS + 5):
        st.append_turn("c", {"question": f"q{i}"})
    turns = st.get("c")["turns"]
    assert len(turns) == MAX_TURNS and turns[-1]["question"] == f"q{MAX_TURNS + 4}"
