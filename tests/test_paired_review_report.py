"""Sender-facing readers for two real detached returns to one portable handoff."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from handoff_packet import build, inspect_packet
from paired_review import compare_returns
from paired_review_report import CATEGORIES, render_html, render_text
from reviewer_response import build_response
from store import DEMO_ADDRESS, TOKEN, Store
from test_handoff_review import Document
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def answer(n, disposition, field=None, claim=None, note="Read from this alert."):
    result = dict(number=n, disposition=disposition, note=note)
    if field is not None:
        result.update(field=field, claim=claim)
    return result


class PairedReviewReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory)/"watch.sqlite")
            collection = Collection(store)
            work = Casework(store,collection)
            collection.after_window = work.evaluate_in
            wid = collection.create_watch("Fixture scope","synthetic",DEMO_ADDRESS,FIXTURE_START,FIXTURE_END)["id"]
            work.create_rule(wid,"Incoming token", "in",TOKEN,"100")
            collection.run(wid)
            cls.alert, = work.inbox(wid)
            cid = work.open_case(cls.alert["id"],"Receipt investigation")["id"]
            cls.packet = work.export(cid)
        cls.raw = json.dumps(cls.packet,indent=2).encode()

    def report(self, *, labels=("Desk label","Desk label"), question=None, title="Compare returned observations",
               note="Left side lacked an explanation."):
        a = self.alert
        token_claim = f"{TOKEN}:{a['raw_amount']}"
        questions = [question or "Do the sources identify the transfer's cause?", "Which asset and amount were recorded?",
                     "What does the witness contain?", "Can we check the window?", "Which interpretation remains open?",
                     "Was this exact event recorded?"]
        brief = dict(title=title,prepared_by="Sender",purpose="Read the returned claims and the original event.",
                     questions=[dict(alert_id=a["id"],question=q) for q in questions])
        env = build(self.raw,brief)
        checked = (env,*inspect_packet(env))
        left = build_response(checked,labels[0],[
            answer(1,"supported","event",a["event_id"],"This is the event ID."),
            answer(2,"supported","amount",token_claim),
            answer(3,"supported","block",str(a["block_number"])),
            answer(4,"unresolved",note=note),
            answer(5,"unresolved",note="First desk is awaiting source context."),
            answer(6,"supported","event",a["event_id"]),
        ])
        right = build_response(checked,labels[1],[
            answer(1,"supported","event",a["event_id"],"The cause is outside this observation."),
            answer(2,"contradicted","amount","native:"+a["raw_amount"]),
            answer(3,"supported","direction","in"),
            answer(4,"supported","window",f"{FIXTURE_START}..{FIXTURE_START+3}"),
            answer(5,"unresolved",note="Second desk has no explanation in this file."),
            answer(6,"supported","event",a["event_id"]),
        ])
        return compare_returns(checked,left,right)

    def test_all_predicate_relationships_visible_and_distinct_from_note_text(self):
        report=self.report()
        self.assertEqual(report["counts"]["attention"],5)
        for output in (render_text(report)," ".join(Document(render_html(report)).text)):
            for label in CATEGORIES.values():
                self.assertIn(label,output)
            for note in ("This is the event ID.", "The cause is outside this observation.",
                         "Left side lacked an explanation.", "First desk is awaiting source context.",
                         "Second desk has no explanation in this file."):
                self.assertIn(note,output)
            self.assertIn("No predicate submitted",output)
            self.assertIn("Reviewer note text differs",output)
            self.assertIn("opposite dispositions",output)
            self.assertIn("independent authorship",output)
            self.assertIn("agreement on meaning",output)

    def test_expected_observed_result_and_attribution_stay_on_their_respective_sides(self):
        report=self.report(labels=("Reviewer Alpha","Reviewer Beta"))
        text=render_text(report)
        section=text.split("Question 2 from sender\n",1)[1].split("Question 3 from sender\n",1)[0]
        left,right=section.split("Right file · Reviewer Beta\n")
        self.assertIn("Left file · Reviewer Alpha",left)
        self.assertIn("Reviewer disposition · supported",left)
        self.assertIn("Reviewer disposition · contradicted",right)
        asset_amount=f"{TOKEN}:48000000"
        self.assertIn("Expected by reviewer · "+asset_amount,left)
        self.assertIn("Expected by reviewer · native:48000000",right)
        self.assertIn("Observed in source · "+asset_amount,left)
        self.assertIn("Observed in source · "+asset_amount,right)
        self.assertIn("Exact comparison · Equal",left)
        self.assertIn("Exact comparison · Different",right)
        self.assertIn("A literal differs from the observed value",section)
        self.assertIn("Same field, different literals",section)

    def test_all_sources_digests_question_hashes_and_empty_coverage_visible(self):
        report=self.report()
        before=copy.deepcopy(report)
        for output in (render_text(report)," ".join(Document(render_html(report)).text)):
            for value in (report["left"]["response_sha256"],report["right"]["response_sha256"],
                          *report["source"].values(), self.packet["case"]["alerts"][0]["evidence_sha256"],
                          self.alert["event_id"], self.packet["case"]["alerts"][0]["evidence"]["witness"]["parent_hash"],
                          f"{FIXTURE_START+4}–{FIXTURE_END}", "Observed empty ranges","Unobserved ranges"):
                self.assertIn(value,output)
            for q in report["questions"]:
                self.assertIn(q["question_sha256"],output)
        self.assertEqual(before,report)

    def test_local_links_reach_one_evidence_record_and_exact_attention_questions(self):
        report=self.report()
        html=render_html(report)
        doc=Document(html)
        aid=self.alert["id"]
        menu=html.split("Attention index · ",1)[1].split("</p>",1)[0]
        for n in range(1,6):
            self.assertIn(f'href="#q-{n}"',menu)
        self.assertNotIn('href="#q-6"',menu)
        self.assertEqual(sum(tag=="article" and attrs["id"]==f"alert-{aid}" for tag,attrs in doc.tags),1)
        self.assertEqual(sum(attrs.get("href")==f"#alert-{aid}" for _,attrs in doc.tags),6)
        ids={attrs["id"] for _,attrs in doc.tags if "id" in attrs}
        for tag,attrs in doc.tags:
            self.assertNotIn(tag,("link","form","img","object","iframe","script"))
            if "href" in attrs:
                self.assertTrue(attrs["href"].startswith("#"))
                self.assertIn(attrs["href"][1:],ids)
        self.assertTrue(any("default-src 'none'" in attrs.get("content","") for _,attrs in doc.tags))
        self.assertIn("@media print",html)
        self.assertIn("@media(max-width",html)

    def test_untrusted_question_name_title_and_unresolved_note_are_inert(self):
        attack='</h4><img src="x" onerror="alert(1)"><script>X</script>\nspoof\u202eend'
        report=self.report(labels=(attack,"B"),question=attack,title=attack,note=attack)
        html=render_html(report)
        for presentation in (render_text(report),html):
            self.assertNotIn("\nspoof",presentation)
            self.assertNotIn("\u202e",presentation)
            self.assertIn(r"\u000aspoof\u202eend",presentation)
        self.assertNotIn("<img",html)
        self.assertNotIn("<script",html)
        doc=Document(html)
        self.assertEqual(sum(tag=="h1" for tag,_ in doc.tags),1)
        self.assertIn('<img src="x" onerror="alert(1)">'," ".join(doc.text))
        for _,attrs in doc.tags:
            self.assertFalse(any(k.startswith("on") or k=="src" for k in attrs))
