from __future__ import annotations

import pytest
from conftest import SEARCHES, load
from relevance import judge, subject_terms


def kept(saved: dict) -> dict[str, str]:
    terms = subject_terms(saved["query"])
    judged = {r["title"]: judge(r, terms)[0] for r in saved["results"]}
    return {title: match for title, match in judged.items() if match != "off"}


def test_a_search_that_fell_back_to_any_word_loses_its_noise():
    titles = kept(load("any_word_prix_transport_commercants"))
    assert "Les tricycles à Bamako : entre utilité économique et anarchie sur les routes" in titles
    assert titles["Découverte du marché de la poterie à Bamako"] == "mention"  # "prix ... coûts de transport"
    for noise in ("Yèlè Awards", "bon élève", "aéronefs", "Sommaire", "KAMAZ"):
        assert not any(noise in t for t in titles), noise
    assert len(titles) <= 8  # of 20


def test_a_good_search_keeps_its_reports_and_drops_passing_mentions():
    titles = kept(SEARCHES["énergie solaire"])
    assert len(titles) >= 15
    assert titles["Électrification solaire de centres de santé"] == "about"
    assert "Retour du Président Assimi Goïta de Russie" not in titles


def test_an_angle_just_outside_the_excerpt_still_counts():
    # Kibaru cut "Le prix d'achat du coton est maintenu" from the start of this excerpt.
    report = next(r for r in SEARCHES["prix engrais"]["results"] if r["id"] == "n2AhXIhjbe8_story-002")
    terms = subject_terms("prix engrais")
    assert "prix" not in report["snippet"]
    assert judge(report, terms, in_report=terms) == ("mention", [])
    assert judge(report, terms)[0] == "off"


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Le prix du riz au Mali", ["prix", "riz"]),
        ("logements sociaux 2026", ["logement", "social"]),
        ("délestage électricité", ["delestage"]),  # the same thing for ORTM
        ("de la", []),
    ],
)
def test_subject_terms(subject, expected):
    assert list(subject_terms(subject)) == expected


def test_plural_and_accents_do_not_matter():
    report = {"title": "Visite de chantiers", "summary": "Des LOGEMENTS SOCIAUX à Kati", "match_source": "fts"}
    assert judge(report, subject_terms("logement social")) == ("about", [])


def test_every_word_must_be_there_for_two_words():
    report = {"title": "Point de presse du ministre du Pétrole", "topics": ["Énergie"], "match_source": "entity"}
    assert judge(report, subject_terms("énergie solaire"))[0] == "off"
