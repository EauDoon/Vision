"""Read a detached response against the original case, without treating a field check as a finding."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from handoff_packet import build, inspect_packet
from reviewer_response import build_response, check_response
from reviewer_response_report import make_report, render_html, render_text
from store import DEMO_ADDRESS, TOKEN, Store
from test_handoff_review import Document
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_START, FIXTURE_END


class ReviewerResponseReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root=tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        store=Store(Path(root.name)/"db.sqlite")
        collection=Collection(store)
        work=Casework(store,collection)
        collection.after_window=work.evaluate_in
        wid=collection.create_watch("Sample watch","synthetic",DEMO_ADDRESS,FIXTURE_START,FIXTURE_END)["id"]
        work.create_rule(wid,"Token receipt","in",TOKEN,"10")
        collection.run(wid)
        alert=work.inbox(wid)[0]
        cid=work.open_case(alert["id"],"Unclosed observation")["id"]
        cls.raw=(json.dumps(work.export(cid),indent=2)+"\n").encode()
        cls.aid=alert["id"]

    def pair(self, prompts, answers, reviewer="Receiving desk", **brief_fields):
        brief=dict(title="Receipt confirmation",prepared_by="Sending desk",purpose="Review this observation",
                   questions=[dict(alert_id=self.aid,question=q) for q in prompts])
        brief.update(brief_fields)
        envelope=build(self.raw,brief)
        checked=(envelope,*inspect_packet(envelope))
        response=build_response(checked,reviewer,answers)
        rows=check_response(checked,response)
        return checked,response,rows

    def mixed(self):
        prompts=["Who controls this address?", "Was the amount denominated in native ETH?", "Why did it move?"]
        answers=[
            dict(number=1,disposition="supported",field="amount",claim=TOKEN+":48000000",
                 note="I checked the recorded amount only."),
            dict(number=2,disposition="contradicted",field="amount",claim="native:48000000",
                 note="The number matches, but the asset is different."),
            dict(number=3,disposition="unresolved",note="No cause is present in the source."),
        ]
        return self.pair(prompts, list(reversed(answers)))

    def test_mechanical_result_is_scoped_to_claim_even_for_semantically_unrelated_question(self):
        checked,response,rows=self.mixed()
        report=make_report(checked,response,rows)
        a=report["answers"][0]
        self.assertEqual((a["question"],a["disposition"],a["note"]),
                         ("Who controls this address?","supported","I checked the recorded amount only."))
        self.assertEqual(a["comparison"],dict(field="amount",expected=TOKEN+":48000000",
                                              observed=TOKEN+":48000000",result="equal"))
        self.assertIn("human assessment",report["verification_scope"])
        outputs=(render_text(report), " ".join(Document(render_html(report)).text))
        for output in outputs:
            for term in ("Reviewer disposition","Evidence field check","Selected field","Exact asset and raw amount",
                         "Expected by reviewer","Observed in source","human assessment","self-declared","unsigned",
                         "ownership of an address","cause of a transfer"):
                self.assertIn(term,output)
            self.assertLess(output.index("human assessment"),output.index("Who controls this address?"))

    def test_unresolved_keeps_the_actual_witness_and_no_predicate(self):
        checked,response,rows=self.mixed()
        m=make_report(checked,response,rows)
        self.assertEqual(json.loads(json.dumps(m)),m)
        self.assertEqual(m["counts"],dict(questions=3,submitted_answers=3,field_checks=2,
                                          supported=1,contradicted=1,unresolved=1))
        self.assertEqual(m["case"]["status"],"open")
        unresolved=m["answers"][-1]
        self.assertIsNone(unresolved["comparison"])
        self.assertEqual(unresolved["disposition"],"unresolved")
        self.assertEqual(unresolved["evidence"]["asset"],TOKEN)
        self.assertEqual(unresolved["evidence"]["raw_amount"],"48000000")
        self.assertEqual(unresolved["evidence"]["witness"]["window_start"],FIXTURE_START)
        self.assertEqual(unresolved["evidence"]["evidence_sha256"],unresolved["anchor"]["evidence_sha256"])
        for output in (render_text(m)," ".join(Document(render_html(m)).text)):
            self.assertIn("No predicate submitted. No field comparison was made.",output)
            self.assertIn("Recorded case status",output)
            self.assertIn("3 of 3",output)
            self.assertIn("Unresolved questions",output)
            self.assertIn(f"{FIXTURE_START+4}–{FIXTURE_END}",output)
            self.assertIn(unresolved["evidence"]["witness"]["block_hash"],output)

    def test_same_number_and_different_asset_comparison_exposes_both_literals(self):
        m=make_report(*self.mixed())
        mismatch=m["answers"][1]["comparison"]
        self.assertEqual(mismatch,dict(field="amount",expected="native:48000000",observed=TOKEN+":48000000",
                                       result="different"))
        self.assertEqual(m["answers"][1]["evidence"]["rule_min_raw"],"10")
        for output in (render_text(m)," ".join(Document(render_html(m)).text)):
            self.assertIn("native:48000000",output)
            self.assertIn(TOKEN+":48000000",output)
            self.assertIn("Different",output)

    def test_all_supported_fields_and_separate_source_hashes_are_visible(self):
        fields={"event":"fixture:eth:3","block":str(FIXTURE_START+3),"window":f"{FIXTURE_START}..{FIXTURE_START+3}",
                "amount":TOKEN+":48000000","direction":"in"}
        answers=[dict(number=i,disposition="supported",field=k,claim=v,note="Read from linked source.")
                 for i,(k,v) in enumerate(fields.items(),1)]
        checked,response,rows=self.pair([f"Check {k}." for k in fields],answers)
        before=copy.deepcopy((checked,response,rows))
        m=make_report(checked,response,rows)
        self.assertEqual(before,(checked,response,rows))
        self.assertEqual([r["comparison"]["field"] for r in m["answers"]],list(fields))
        self.assertEqual(m["source"],dict(handoff_sha256=checked[0]["sha256"],raw_sha256=hashlib.sha256(self.raw).hexdigest(),
                                          packet_sha256=checked[1]["sha256"],response_sha256=response["sha256"]))
        self.assertEqual(m["coverage"]["unobserved_ranges"],[[FIXTURE_START+4,FIXTURE_END]])
        for output in (render_text(m)," ".join(Document(render_html(m)).text)):
            for checksum in m["source"].values():
                self.assertIn(checksum,output)
            for answer in response["answers"]:
                self.assertIn(answer["question_sha256"],output)
            self.assertIn("inclusive",output)

    def test_untrusted_sender_question_name_note_and_title_are_escaped_in_both_formats(self):
        payload='</title><img src=x onerror="alert(1)"><script>bad()</script>&\u202e\nFake heading'
        checked,response,rows=self.pair([payload],[dict(number=1,disposition="unresolved",note=payload)],
                                        reviewer=payload,title=payload,prepared_by=payload,purpose=payload)
        m=make_report(checked,response,rows)
        html=render_html(m)
        doc=Document(html)
        for output in (html,render_text(m)):
            self.assertNotIn("\nFake heading",output)
            self.assertNotIn("\u202e",output)
            self.assertIn(r"\u202e\u000aFake heading",output)
        self.assertNotIn("<script",html)
        self.assertNotIn("<img",html)
        self.assertIn('<img src=x onerror="alert(1)">'," ".join(doc.text))
        self.assertEqual(sum(tag=="h1" for tag,_ in doc.tags),1)
        self.assertTrue(any(attrs.get("name")=="viewport" for _,attrs in doc.tags))
        self.assertTrue(any("default-src 'none'" in attrs.get("content","") for _,attrs in doc.tags))
        self.assertIn("@media print",html)
        self.assertIn("@media(max-width",html)
        for tag,attrs in doc.tags:
            self.assertNotIn(tag,("script","iframe","object","img","link","form"))
            self.assertFalse(any(k.startswith("on") or k=="src" for k in attrs))
            if "href" in attrs:
                self.assertTrue(attrs["href"].startswith("#"))
