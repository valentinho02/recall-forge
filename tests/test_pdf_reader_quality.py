import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pymupdf
from pdf_reader_quality import read_full_pdf, unpack_layout
from personal_pdf import prepare_document, batch_sources, generate_cards
from scope_analyzer import Document, Page

class WholePdf(unittest.TestCase):
    def test_23_page_document_no_truncation_ocr_and_provenance(self):
        with tempfile.TemporaryDirectory() as d, pymupdf.open() as pdf:
            for i in range(23):
                page=pdf.new_page()
                if i!=12: page.insert_text((72,72),f"Study content on page {i+1}: memory organization.")
            path=Path(d)/"doc.pdf";pdf.save(path)
            def parse(key, raw, force):
                with pymupdf.open(stream=raw,filetype="pdf") as piece:
                    return {"elements":[{"page":i+1,"category":"paragraph",
                        "content":{"text":p.get_text().strip() or "Recovered scan of memory organization."}}
                        for i,p in enumerate(piece)]}
            with patch("pdf_reader_quality.parse_layout",side_effect=parse) as mock:
                steps=[]
                doc,info=read_full_pdf(path,"key",progress=lambda *step:steps.append(step))
            self.assertEqual(steps[0],("inspecting",0,23))
            self.assertEqual(steps[-1],("reading",23,23))
            self.assertEqual([p.number for p in doc.pages],list(range(1,24)))
            self.assertEqual(info["ocr_pages"],1)
            self.assertEqual(mock.call_count,4)
            self.assertIn("Recovered scan",doc.pages[12].text)
            self.assertIn("page 23",doc.pages[-1].text)
            self.assertTrue(all(p.readable for p in doc.pages))
    def test_changed_number_retries_then_excludes(self):
        with tempfile.TemporaryDirectory() as d, pymupdf.open() as pdf:
            page=pdf.new_page()
            page.insert_text((72,72),"The logical address is 4096 and its corresponding physical memory mapping is valid.")
            path=Path(d)/"doc.pdf";pdf.save(path)
            wrong={"elements":[{"page":1,"category":"paragraph","content":{"text":
                "The logical address is 4097 and its corresponding physical memory mapping is valid."}}]}
            with patch("pdf_reader_quality.parse_layout",return_value=wrong) as parse:
                doc,info=read_full_pdf(path,"key")
            self.assertEqual(parse.call_count,2)
            self.assertFalse(doc.pages[0].readable)
            self.assertEqual(info["reading_mismatch_pages"],[1])
    def test_invalid_page_mapping_rejected(self):
        with self.assertRaises(RuntimeError):
            unpack_layout({"elements":[{"page":0}]},[15])
    def test_figure_excluded_and_broken_not_invented(self):
        result=unpack_layout({"elements":[{"page":1,"category":"figure","content":{"text":"Invented graph conclusion"}},
            {"page":1,"category":"paragraph","content":{"text":"Broken \ufffd content"}},
            {"page":2,"category":"paragraph","content":{"text":"Memory is used to store data and instructions."}}]},[15,16])
        self.assertEqual(result[15],"")
        self.assertIn("Memory",result[16])
    def test_all_chunks_pass_through_generation_batches(self):
        doc=Document("long.pdf",25,[Page(i,("memory organization and address translation. "*40)+str(i),True) for i in range(1,26)])
        _,_,chunks,_=prepare_document(doc,"owner","study","study","corpus","운영체제",10,"long.pdf")
        seen=[]
        def call(client,model,prompt,payload,schema,**kwargs):
            seen.extend(c["chunk_id"] for c in payload["sources"])
            return {"items":[]},{}
        with patch("personal_pdf.call_json",side_effect=call):
            steps=[]
            generate_cards(None,chunks,10,"study","corpus","gen","qa",[],lambda *step:steps.append(step))
        self.assertEqual(steps[-1],("generating",2*len(list(batch_sources(chunks))),2*len(list(batch_sources(chunks)))))
        self.assertEqual(seen,[c["chunk_id"] for c in chunks])
        self.assertGreater(len(list(batch_sources(chunks))),1)
