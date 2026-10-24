"""The ingested Act and Rules carry the provisions the checks cite."""

from tenders import law, statutory


def test_every_cited_provision_is_present():
    for c in statutory.CATALOGUE:
        assert law.section(c["doc"], c["num"]) is not None, c["cite"]


def test_rule_20_reads_as_amended():
    text = law.section("rules2000", "20")["text"]
    assert "fifteen days" in text and "thirty days" in text and "[ten crore]" in text
    assert "superior to the Tender Inviting Authority" in text


def test_the_act_and_rules_are_complete():
    nums = {s["num"] for s in law.load()["sections"] if s["doc"] == "act1998"}
    assert nums == {str(i) for i in range(1, 24)}
    rules = {s["num"] for s in law.load()["sections"] if s["doc"] == "rules2000"}
    assert {"14", "18", "20", "21", "23", "31-A", "33"} <= rules
