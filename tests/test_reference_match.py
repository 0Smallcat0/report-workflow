"""A DOI that resolves is not a reference that checks out.

``_verify_doi`` passed any DOI doi.org would redirect, so a reference with
invented authors and a real DOI pasted in -- "DOIs were either fabricated or
they linked to another article", the commonest complaint about AI-written
references -- was reported as verified. These tests pin the comparison that
replaced it, against canned registry answers so no test touches the network.
"""
import json
import unittest

from report_workflow import reference_match as rm

LLAMA_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2302.13971v1</id>
    <published>2023-02-27T17:11:15Z</published>
    <updated>2023-02-27T17:11:15Z</updated>
    <title>LLaMA: Open and Efficient Foundation Language Models</title>
    <author><name>Hugo Touvron</name></author>
    <author><name>Thibaut Lavril</name></author>
    <author><name>Gautier Izacard</name></author>
    <author><name>Xavier Martinet</name></author>
    <author><name>Marie-Anne Lachaux</name></author>
    <author><name>Timothée Lacroix</name></author>
    <author><name>Guillaume Lample</name></author>
  </entry>
</feed>"""

WAKEFIELD_CSL = {
    "title": "RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and "
    "pervasive developmental disorder in children",
    "author": [
        {"given": "AJ", "family": "Wakefield"},
        {"given": "SH", "family": "Murch"},
        {"given": "A", "family": "Anthony"},
    ],
    "issued": {"date-parts": [[1998, 2]]},
    "updated-by": [
        {
            "DOI": "10.1016/s0140-6736(10)60175-4",
            "type": "retraction",
            "label": "Retraction",
            "source": "retraction-watch",
            "updated": {"date-parts": [[2010, 2, 6]]},
        }
    ],
}

SSA_CSL = {
    "title": "Efficiently computing static single assignment form and the control dependence graph",
    "author": [
        {"given": "Ron", "family": "Cytron"},
        {"given": "Jeanne", "family": "Ferrante"},
        {"given": "Barry K.", "family": "Rosen"},
        {"given": "Mark N.", "family": "Wegman"},
        {"given": "F. Kenneth", "family": "Zadeck"},
    ],
    "issued": {"date-parts": [[1991, 10]]},
}


def registry(answers):
    """A fake HTTP GET that answers from a {url-substring: (status, body)} table."""

    calls = []

    def get(url, headers):
        calls.append(url)
        for key, (status, body) in answers.items():
            if key in url:
                return status, body if isinstance(body, str) else json.dumps(body)
        raise AssertionError(f"unexpected request {url}")

    get.calls = calls
    return get


class DoiComparisonTest(unittest.TestCase):
    def test_a_reference_that_names_its_doi_record_is_verified(self):
        get = registry({"doi.org/10.1145/115372.115320": (200, SSA_CSL)})
        check = rm.check_reference(
            "Cytron, R., Ferrante, J., Rosen, B. K., Wegman, M. N., & Zadeck, F. K. (1991). "
            "Efficiently computing static single assignment form and the control dependence "
            "graph. ACM TOPLAS, 13(4), 451-490. https://doi.org/10.1145/115372.115320",
            get=get,
        )
        self.assertEqual(check.status, rm.VERIFIED, check.message)
        self.assertEqual(check.identifier, "doi:10.1145/115372.115320")

    def test_a_real_doi_under_another_title_is_a_mismatch(self):
        """The case resolve-only checking passed: the DOI exists, the work does not."""

        get = registry({"doi.org/10.1145/115372.115320": (200, SSA_CSL)})
        check = rm.check_reference(
            "Nguyen, T., & Patel, R. (2021). Adaptive caching for serverless inference "
            "pipelines. ACM TOPLAS, 13(4), 451-490. https://doi.org/10.1145/115372.115320",
            get=get,
        )
        self.assertEqual(check.status, rm.MISMATCH)
        self.assertIn("Efficiently computing static single assignment form", check.message)
        self.assertIn("not the work this reference names", check.message)

    def test_an_unregistered_doi_is_not_found(self):
        get = registry({"doi.org/": (404, "")})
        check = rm.check_reference("Smith, J. (2020). A title. doi: 10.9999/does-not-exist", get=get)
        self.assertEqual(check.status, rm.NOT_FOUND)

    def test_a_retraction_the_reference_does_not_mention_is_reported(self):
        get = registry({"doi.org/": (200, WAKEFIELD_CSL)})
        reference = (
            "Wakefield, A. J., Murch, S. H., & Anthony, A. (1998). Ileal-lymphoid-nodular "
            "hyperplasia, non-specific colitis, and pervasive developmental disorder in "
            "children. The Lancet, 351(9103), 637-641. https://doi.org/10.1016/S0140-6736(97)11096-0"
        )
        check = rm.check_reference(reference, get=get)
        self.assertEqual(check.status, rm.RETRACTED)
        self.assertIn("10.1016/s0140-6736(10)60175-4", check.message)

        acknowledged = rm.check_reference(reference + " (Retracted 2010)", get=get)
        self.assertEqual(acknowledged.status, rm.VERIFIED)

    def test_a_registry_that_cannot_be_reached_is_not_a_verdict(self):
        def offline(url, headers):
            raise rm.LookupUnavailable("network down")

        check = rm.check_reference("Smith, J. (2020). A title. doi: 10.1000/xyz", get=offline)
        self.assertEqual(check.status, rm.UNREACHABLE)
        self.assertEqual(check.identifier, "doi:10.1000/xyz")
        self.assertIn("could not be checked", check.message)


class ArxivComparisonTest(unittest.TestCase):
    def test_invented_coauthors_on_a_real_preprint_are_a_mismatch(self):
        """A reference from the Badalova & Mayr dataset: real title, real ID, wrong authors."""

        get = registry({"export.arxiv.org": (200, LLAMA_ATOM)})
        check = rm.check_reference(
            "Hugo Touvron, Thibaut Martin, Kevin Stone, Marie-Anne Lachaux, Timothee Albert, "
            "et al. Llama: Open and efficient foundation language models. arXiv preprint "
            "arXiv:2302.13971, 2023",
            get=get,
        )
        self.assertEqual(check.status, rm.MISMATCH)
        self.assertIn("Stone", check.unmatched_authors)
        self.assertIn("Albert", check.unmatched_authors)
        self.assertNotIn("Touvron", check.unmatched_authors)

    def test_the_same_preprint_cited_correctly_is_verified(self):
        get = registry({"export.arxiv.org": (200, LLAMA_ATOM)})
        check = rm.check_reference(
            "Touvron, H., Lavril, T., Izacard, G., et al. (2023). LLaMA: Open and efficient "
            "foundation language models. arXiv:2302.13971",
            get=get,
        )
        self.assertEqual(check.status, rm.VERIFIED, check.message)

    def test_a_placeholder_identifier_is_not_an_identifier(self):
        get = registry({})
        check = rm.check_reference(
            "Nuo Lou and et al. Dsp: Diffusion-based span prediction for masked text modeling. "
            "arXiv preprint arXiv:2305.XXXX, 2023",
            get=get,
        )
        self.assertEqual(check.status, rm.NOT_FOUND)
        self.assertEqual(get.calls, [])


class NotSomebodyElsesPaperTest(unittest.TestCase):
    """A title that differs from the record's without the work being another one."""

    RECORD = rm.WorkRecord(
        title="Agent-Based Simulation of a Financial Market with Large Language Models",
        authors=("Ryuji Hashimoto", "Takehiro Takayanagi", "Masahiro Suzuki", "Kiyoshi Izumi"),
        years=(2025,), source="arxiv.org", identifier="arXiv:2510.12189",
    )

    def test_a_preprint_retitled_at_publication_is_left_to_a_person(self):
        check = rm.compare(
            "Hashimoto, R., Takayanagi, T., Suzuki, M., & Izumi, K. (2026). LLM agents reveal how human bias "
            "shapes path-dependent dynamics. J. Comput. Soc. Sci. 9(2); arXiv:2510.12189.", self.RECORD)
        self.assertEqual(check.status, rm.NEEDS_REVIEW)
        self.assertIn("same authors", check.message)

    def test_other_authors_and_another_title_still_mismatch(self):
        check = rm.compare(
            "Chen, L., & Park, S. (2025). Fairness audits of hiring tools. arXiv:2510.12189.", self.RECORD)
        self.assertEqual(check.status, rm.MISMATCH)

    def test_a_shortened_title_alone_is_left_to_a_person(self):
        self.assertEqual(
            rm.compare("Agent-Based Simulation (arXiv:2510.12189)", self.RECORD).status, rm.NEEDS_REVIEW)


class SearchTest(unittest.TestCase):
    def test_absence_from_the_indexes_is_not_called_fabrication(self):
        get = registry({
            "api.crossref.org": (200, {"message": {"items": []}}),
            "api.openalex.org": (200, {"results": []}),
            "open-research-europe": (403, ""),
        })
        check = rm.check_reference(
            "European Commission. (2025). Open Research Europe: Full article corpus. "
            "https://open-research-europe.ec.europa.eu",
            get=get,
        )
        self.assertEqual(check.status, rm.NEEDS_REVIEW)
        self.assertIn("no Crossref or OpenAlex record carries its title", check.message)
        self.assertIn("answered 403", check.message)

    def test_a_search_hit_must_carry_the_title_not_just_resemble_it(self):
        crossref = {"message": {"items": [{
            "DOI": "10.1000/other",
            "title": ["Semantic similarity measures in ontologies"],
            "author": [{"given": "A", "family": "Other"}],
            "issued": {"date-parts": [[2008]]},
        }]}}
        get = registry({
            "api.crossref.org": (200, crossref),
            "api.openalex.org": (200, {"results": []}),
        })
        check = rm.check_reference(
            "Shyam Fernando and Mark Stevenson. Semantic similarity based on lexical "
            "substitution. In Proceedings of ACL-08: HLT, pp. 756-764, 2008",
            get=get,
        )
        self.assertEqual(check.status, rm.NEEDS_REVIEW)

    def test_a_found_title_under_other_authors_is_a_mismatch(self):
        openalex = {"results": [{
            "title": "Semantically Diverse Language Generation for Uncertainty Estimation in Language Models",
            "authorships": [
                {"author": {"display_name": "Lukas Aichberger"}},
                {"author": {"display_name": "Kajetan Schweighofer"}},
                {"author": {"display_name": "Sepp Hochreiter"}},
            ],
            "publication_year": 2024,
            "doi": "https://doi.org/10.48550/arxiv.2406.04306",
        }]}
        get = registry({
            "api.crossref.org": (200, {"message": {"items": []}}),
            "api.openalex.org": (200, openalex),
        })
        check = rm.check_reference(
            "Franz Aichberger, Lily Chen, and John Smith. Semantically diverse language "
            "generation for uncertainty estimation in language models. In International "
            "Conference on Learning Representations (ICLR), 2025",
            get=get,
        )
        self.assertEqual(check.status, rm.MISMATCH)
        self.assertEqual(set(check.unmatched_authors), {"Chen", "Smith"})


NO_INDEX = {
    "api.crossref.org": (200, {"message": {"items": []}}),
    "api.openalex.org": (200, {"results": []}),
}


class PageTitleTest(unittest.TestCase):
    """A statute, a course or a news story is in no index, but its page names itself."""

    def test_a_page_whose_title_the_reference_names_is_verified(self):
        get = registry({
            **NO_INDEX,
            "law.moj.gov.tw": (200, "<html><head><title>人工智慧基本法-全國法規資料庫</title></head></html>"),
        })
        check = rm.check_reference(
            "人工智慧基本法（2026 年 1 月 14 日制定公布）。全國法規資料庫。取自 "
            "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=H0160093",
            get=get,
        )
        self.assertEqual(check.status, rm.VERIFIED, check.message)
        self.assertIn("人工智慧基本法", check.message)

    def test_og_title_is_the_page_title(self):
        page = '<meta property="og:title" content="AI Essentials"><title>Coursera | Online Courses</title>'
        get = registry({**NO_INDEX, "coursera.org": (200, page)})
        check = rm.check_reference(
            "Holweg, M. (n.d.). AI Essentials [MOOC]. Coursera. https://www.coursera.org/learn/ai-essentials",
            get=get,
        )
        self.assertEqual(check.status, rm.VERIFIED, check.message)

    def test_the_site_name_alone_does_not_verify(self):
        """Another law on the same site shares "全國法規資料庫", not the law's name."""

        get = registry({
            **NO_INDEX,
            "law.moj.gov.tw": (200, "<title>個人資料保護法-全國法規資料庫</title>"),
        })
        check = rm.check_reference(
            "人工智慧基本法。全國法規資料庫。取自 https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=H0160093",
            get=get,
        )
        self.assertEqual(check.status, rm.NEEDS_REVIEW)
        self.assertIn("個人資料保護法", check.message)

    def test_the_address_is_not_where_the_title_is_found(self):
        get = registry({**NO_INDEX, "example.org": (200, "<title>Learning Tays Introduction</title>")})
        check = rm.check_reference(
            "Lee, P. (2016). A post. https://example.org/learning-tays-introduction/", get=get
        )
        self.assertEqual(check.status, rm.NEEDS_REVIEW)

    def test_a_page_that_cannot_be_opened_stays_for_a_person(self):
        indexes = registry(NO_INDEX)

        def get(url, headers):
            if "gartner.com" in url:
                raise rm.LookupUnavailable("timed out")
            return indexes(url, headers)

        check = rm.check_reference("Gartner. (n.d.). Hype Cycle. https://www.gartner.com/en/x", get=get)
        self.assertEqual(check.status, rm.NEEDS_REVIEW)
        self.assertIn("could not be opened", check.message)



KUHN = (
    "Lorenz Kuhn, Yarin Gal, and Sebastian Farquhar. Semantic uncertainty: Linguistic "
    "invariances for uncertainty estimation in natural language generation. In International "
    "Conference on Learning Representations (ICLR), 2023"
)


class TitleSearchTest(unittest.TestCase):
    """A conference paper with no DOI: the whole reference is a poor query, its title a good one."""

    def test_the_title_is_picked_out_of_every_common_style(self):
        cases = {
            KUHN: "Semantic uncertainty: Linguistic invariances for uncertainty estimation in "
            "natural language generation",
            "Atanassova, I., & Bertin, M. (2024). Breaking Boundaries in Citation Parsing: A "
            "Comparative Study of Generative LLMs and Traditional Out-of-the-box Citation Parsers. "
            "Proceedings of the 14th Workshop on Mining Scientific Publications": "Breaking Boundaries "
            "in Citation Parsing: A Comparative Study of Generative LLMs and Traditional "
            "Out-of-the-box Citation Parsers",
            "Caifan Du, James Howison, and Patrice Lopez. “Softcite: Automatic Extraction of "
            "Software Mentions in Research Literature”. In: Poster abstracts of the 1st Workshop": "Softcite: "
            "Automatic Extraction of Software Mentions in Research Literature",
            "Andrey Malinin and Mark Gales. Predictive uncertainty estimation via prior networks. In "
            "Advances in Neural Information Processing Systems (NeurIPS), volume 31, 2018": "Predictive "
            "uncertainty estimation via prior networks",
        }
        for reference, title in cases.items():
            with self.subTest(reference=reference[:40]):
                self.assertEqual(rm.guess_title(reference), title)

    def test_a_paper_the_full_reference_does_not_find_is_found_by_its_title(self):
        found = {"results": [{
            "title": "Semantic Uncertainty: Linguistic Invariances for Uncertainty Estimation in "
            "Natural Language Generation",
            "authorships": [
                {"author": {"display_name": name}}
                for name in ("Lorenz Kuhn", "Yarin Gal", "Sebastian Farquhar")
            ],
            "publication_year": 2023,
            "id": "https://openalex.org/W1",
        }]}
        get = registry({
            "title.search": (200, found),
            "api.crossref.org": (200, {"message": {"items": []}}),
            "api.openalex.org": (200, {"results": []}),
        })
        check = rm.check_reference(KUHN, get=get)
        self.assertEqual(check.status, rm.VERIFIED, check.message)
        self.assertEqual(sum("title.search" in url for url in get.calls), 1)

    def test_the_title_index_is_not_asked_about_a_reference_already_verified(self):
        crossref = {"message": {"items": [{"DOI": "10.1145/115372.115320", **SSA_CSL}]}}
        get = registry({
            "title.search": (200, {"results": []}),
            "api.crossref.org": (200, crossref),
            "api.openalex.org": (200, {"results": []}),
        })
        check = rm.check_reference(
            "Cytron, R., Ferrante, J., Rosen, B. K., Wegman, M. N., & Zadeck, F. K. (1991). "
            "Efficiently computing static single assignment form and the control dependence "
            "graph. ACM TOPLAS, 13(4), 451-490.",
            get=get,
        )
        self.assertEqual(check.status, rm.VERIFIED, check.message)
        self.assertFalse(any("title.search" in url for url in get.calls))

    def test_a_spent_budget_on_the_title_query_is_not_a_missing_reference(self):
        get = registry({
            "title.search": (429, ""),
            "api.crossref.org": (200, {"message": {"items": []}}),
            "api.openalex.org": (200, {"results": []}),
        })
        check = rm.check_reference(KUHN, get=get)
        self.assertEqual(check.status, rm.UNREACHABLE)
        self.assertIn("daily budget", check.message)


class NameParsingTest(unittest.TestCase):
    def test_surnames_come_out_of_every_common_style(self):
        self.assertEqual(
            rm.cited_surnames("Atanassova, I., Bertin, M., & Mayr, P. (2020)."),
            ["Atanassova", "Bertin", "Mayr"],
        )
        self.assertEqual(
            rm.cited_surnames("Daniel Schindler, Benjamin Zapilko, and Frank Krüger."),
            ["Schindler", "Zapilko", "Krüger"],
        )
        self.assertEqual(rm.cited_surnames("S. Zhang, S. Roller, N. Goyal, et al."), ["Zhang", "Roller", "Goyal"])

    def test_an_organisation_is_an_author_with_no_surname(self):
        self.assertEqual(rm.cited_surnames("National Institute of Standards and Technology. (2023)."), [])
        self.assertEqual(rm.cited_surnames("Smith, J., & OWASP Foundation. (2024)."), ["Smith"])

    def test_an_organisation_author_on_its_doi_record_is_verified(self):
        nist = {
            "title": "Artificial Intelligence Risk Management Framework (AI RMF 1.0)",
            "author": [{"given": "Elham", "family": "Tabassi"}],
            "issued": {"date-parts": [[2023, 1]]},
        }
        get = registry({"doi.org/10.6028/NIST.AI.100-1": (200, nist)})
        check = rm.check_reference(
            "National Institute of Standards and Technology. (2023). Artificial intelligence risk "
            "management framework (AI RMF 1.0) (NIST AI 100-1). https://doi.org/10.6028/NIST.AI.100-1",
            get=get,
        )
        self.assertEqual(check.status, rm.VERIFIED, check.message)

    def test_an_escaped_doi_is_read_as_its_characters(self):
        self.assertEqual(
            rm.extract_doi("https://doi.org/10.1002/(SICI)1234-981X(199707)5:3%3C305::AID-EURO184%3E3.0.CO;2-4"),
            "10.1002/(SICI)1234-981X(199707)5:3<305::AID-EURO184>3.0.CO;2-4",
        )

    def test_accents_and_mis_encoding_do_not_make_a_stranger(self):
        missing, cited = rm.unmatched_surnames(
            "Elif Aky?rek and Ondrej Dusek.", ("Ekin Akyürek", "Ondřej Dušek")
        )
        self.assertEqual((missing, cited), ([], 2))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Found on reference lists of published papers, 2026-12-23


def _record(title, *authors, year=2018):
    return rm.WorkRecord(title=title, authors=authors, years=(year,), source="t", identifier="doi:10.1234/t")


def test_a_year_run_on_behind_the_doi_is_not_part_of_it():
    assert rm.extract_doi("Science, 281, https://doi.org/10.1126/science.281.5374.200,1998.") == "10.1126/science.281.5374.200"
    assert rm.extract_doi("https://doi.org/10.1016/j.marchem.2008.10.003,2010b") == "10.1016/j.marchem.2008.10.003"


def test_markup_in_a_registry_title_is_not_words():
    title = rm._csl_title({"title": ["Source identification of airborne PM\n            <sub>2.5</sub>\n            at the St. Louis Supersite"]})
    assert title == "Source identification of airborne PM2.5 at the St. Louis Supersite"
    check = rm.compare("Lee, J. H. (2018). Source identification of airborne PM2.5 at the St. Louis Supersite.", _record(title, "J. H. Lee"))
    assert check.status == rm.VERIFIED


def test_initials_that_spell_a_title_word_do_not_move_the_authors():
    title = "Reviews and syntheses: Ocean iron fertilization in the Southern Ocean"
    check = rm.compare(f"Yoon, J.-E., Kim, K., and Kim, I.-N.: {title}, Biogeosciences, 2018.", _record(title, "Joo-Eun Yoon", "Kitae Kim", "Il-Nam Kim"))
    assert check.status == rm.VERIFIED


def test_the_volume_a_paper_is_in_does_not_accuse_its_authors():
    reference = "Chow, T. L., & Teugels, J. L. (1979). The sum and maximum of i.i.d. random variables. In P. Mandl and M. Huskova, editors, Proceedings of the Second Prague Symposium on Asymptotic Statistics, pages 81-92."
    check = rm._best_search_verdict(reference, [_record("Proceedings of the Second Prague Symposium on Asymptotic Statistics", "Paul Feder", "Petr Mandl", year=1980)])
    assert check.status == rm.NEEDS_REVIEW


def test_dblp_names_arxiv_papers_as_corr():
    assert rm.extract_arxiv("High fidelity neural audio compression. CoRR, abs/2210.13438.") == "2210.13438"


def test_a_record_short_of_authors_does_not_accuse():
    title = "The design of avalanche protection dams"
    reference = f"Johannesson, T., Gauer, P., and Issler, D.: {title}, 2018. https://doi.org/10.1234/t"
    for authors in (("European Commission. Directorate General for Research",), ("N",), ("Tomas Johannesson",)):
        assert rm.compare(reference, _record(title, *authors)).status == rm.NEEDS_REVIEW
    assert rm.compare(reference, _record(title, "Ann Smith", "Bo Jones")).status == rm.MISMATCH


def test_a_study_group_has_no_surname():
    title = "Benchmarking progress in non-communicable diseases"
    reference = f"NCD Countdown 2030 Collaborators. {title}. Lancet. 2018."
    assert rm.compare(reference, _record(title, "James E Bennett", "Olivia Driscoll")).status != rm.MISMATCH


def test_a_junior_is_not_an_author():
    title = "Toward better understanding of the contiguous rain area method"
    assert rm.compare(f"Ebert, E. E. and Gallus Jr., W. A.: {title}, 2018.", _record(title, "E. Ebert", "W. Gallus")).status == rm.VERIFIED


def test_a_title_inside_a_longer_title_is_another_work():
    reference = "Hoff, M., and Brisse, H.: La vegetation rudérale de la Nouvelle-Calédonie et des îles Loyauté Pacifique sud, 1983."
    check = rm._best_search_verdict(reference, [_record("La Nouvelle-Calédonie et des îles Loyauté Pacifique", "Jean Rallu", year=1983)])
    assert check.status == rm.NEEDS_REVIEW


def test_a_quoted_title_is_the_title():
    assert rm.guess_title("I. Goodfellow et al., “Generative adversarial nets,” in Proc. NeurIPS, vol. 27, 2014.") == "Generative adversarial nets"
