from __future__ import annotations

import asyncio
import sys

import pytest
import server
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client


def call(tool: str, **arguments):
    async def run():
        async with Client(server.mcp) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def ok(tool: str, **arguments) -> dict:
    result = call(tool, **arguments)
    assert not result.is_error, result.content
    return result.structured_content


def error(tool: str, **arguments) -> str:
    result = call(tool, **arguments)
    assert result.is_error
    return result.content[0].text


def test_search_gives_dated_reports_with_a_video_link(kibaru):
    answer = ok("search_reports", subject="prix engrais", date_from="2026-01-01")
    first = answer["reports"][0]
    assert first["date"] == "2026-06-10"
    assert first["video"] == "https://www.youtube.com/watch?v=n2AhXIhjbe8&t=286s"
    assert "15 000 francs CFA" in first["excerpt"]
    assert "not proof" in answer["caution"]
    assert all("sort=relevance" in r for r in kibaru.requests)


def test_reports_that_never_say_prix_are_found_too(kibaru):
    """Kibaru wants every word, so the server asks again without the angles."""
    answer = ok("search_reports", subject="prix engrais", date_from="2026-01-01", limit=30)
    assert [r.split("q=")[1].split("&")[0] for r in kibaru.requests] == ["prix engrais", "engrais"]
    donation = next(r for r in answer["reports"] if r["title"] == "Don d'engrais du Maroc au Mali")
    assert donation["missing_words"] == ["prix"]
    ids = [r["id"] for r in answer["reports"]]
    assert len(ids) == len(set(ids)) == answer["found"]


def test_one_request_when_there_is_no_angle(kibaru):
    ok("search_reports", subject="engrais")
    assert len(kibaru.requests) == 1


def test_a_thin_answer_suggests_the_other_form(kibaru):
    assert "singular and plural" in ok("search_reports", subject="kit solaire")["hint"]
    assert ok("search_reports", subject="énergie solaire")["hint"] == ""


def test_whats_new_is_sorted_by_date_and_says_where_the_archive_ends(kibaru):
    answer = ok("whats_new", subject="énergie solaire", since="2026-12-20")
    dates = [r["date"] for r in answer["reports"]]
    assert dates and dates == sorted(dates, reverse=True) and min(dates) >= "2026-12-20"
    assert answer["archive_until"] == "2026-12-29"
    assert answer["complete"] is True


def test_whats_new_admits_that_it_did_not_see_everything(kibaru):
    # The saved answer says 92 reports and holds only the first ones.
    answer = ok("whats_new", subject="engrais", since="2026-01-01", limit=60)
    assert answer["complete"] is False


def test_read_report_gives_a_second_for_each_line(kibaru):
    answer = ok("read_report", report_id="n2AhXIhjbe8_story-002")
    assert "[500] Assimi Goïta: Le prix d'achat subventionné du sac de 50 kg d'engrais minéraux" in answer["transcript"]
    assert answer["next_second"] is None


def test_speech_left_out_of_the_transcript_is_marked_as_a_gap(kibaru):
    answer = ok("read_report", report_id="QQyDFgt_CZQ_story-002")
    lines = answer["transcript"].split("\n")
    assert lines[1] == "[97] Speaker: NOT TRANSCRIBED [INTERVIEW EN BAMBARA]"
    assert lines[2].startswith("[102] Voix off (traduction): Je suis briquetier")
    assert "NOT TRANSCRIBED" not in lines[3]  # a subtitle holds words
    assert answer["seconds_not_transcribed"] == 5


def test_a_long_report_is_read_in_parts(kibaru, monkeypatch):
    monkeypatch.setattr(server, "TRANSCRIPT_CHARS", 200)
    whole, second = [], 0
    while second is not None:
        part = ok("read_report", report_id="n2AhXIhjbe8_story-002", from_second=second)
        whole += part["transcript"].split("\n")
        second = part["next_second"]
    assert [line.split("]")[0] for line in whole] == ["[262", "[286", "[500", "[507"]


@pytest.mark.parametrize(
    ("tool", "arguments", "says"),
    [
        ("search_reports", {"subject": "de la"}, "concrete French words"),
        ("search_reports", {"subject": "riz", "date_from": "juin 2026"}, "YYYY-MM-DD"),
        ("whats_new", {"subject": "riz", "since": ""}, "since is required"),
        ("read_report", {"report_id": "nope"}, "no such page"),
    ],
)
def test_wrong_input_is_explained(kibaru, tool, arguments, says):
    assert says in error(tool, **arguments)


def test_an_outage_is_never_reported_as_no_result(kibaru):
    kibaru.fail_with = [503, 503]
    assert "does not mean that nothing was found" in error("search_reports", subject="riz")


def test_one_retry_after_a_restart_then_the_cache(kibaru):
    kibaru.fail_with = [503]
    ok("search_reports", subject="engrais")
    ok("search_reports", subject="engrais")
    assert len(kibaru.requests) == 2


def test_no_retry_when_asked_to_slow_down(kibaru):
    kibaru.fail_with = [429]
    assert "slow down" in error("search_reports", subject="riz")
    assert len(kibaru.requests) == 1


def test_the_real_process_over_stdio(kibaru):
    """Start the server the way an MCP client does."""

    async def run():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[server.__file__],
            env={"KIBARU_BASE_URL": kibaru.url},
        )
        async with Client(stdio_client(parameters)) as client:
            tools = await client.list_tools()
            result = await client.call_tool("search_reports", {"subject": "énergie solaire", "limit": 3})
            return [tool.name for tool in tools.tools], result

    names, result = asyncio.run(run())
    assert names == ["search_reports", "whats_new", "read_report"]
    assert len(result.structured_content["reports"]) == 3
