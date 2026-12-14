"""TSV import: the same tab and engine as CSV import, values separated by tabs."""

import io
import time
import unittest
from pathlib import Path

import app as importer
import db_import.delimited as delimited
import db_import.import_jobs as import_jobs
from db_patch import db_patches
from test_csv_sql_export import FakeConnection

METADATA = [("CODE", "varchar", "YES", None), ("FILE_NAME", "varchar", "YES", None),
            ("QTY", "varchar", "YES", None)]
CONFIG = dict(host="example", port=1433, database="test", username="user", password="secret")


class TsvImportTests(unittest.TestCase):
    def setUp(self):
        with import_jobs.IMPORT_JOBS_LOCK:
            import_jobs.IMPORT_JOBS.clear()
        self.addCleanup(self.clear_jobs)

    def clear_jobs(self):
        with import_jobs.IMPORT_JOBS_LOCK:
            for job in import_jobs.IMPORT_JOBS.values():
                if job.get("sql_path"):
                    Path(job["sql_path"]).unlink(missing_ok=True)
            import_jobs.IMPORT_JOBS.clear()

    def patched(self, connection):
        return db_patches(CONFIG, connection)

    def upload(self, client, raw, filename="MSHHKP.tsv"):
        response = client.post("/upload", data={"file": (io.BytesIO(raw), filename)},
                               content_type="multipart/form-data")
        with client.session_transaction() as browser_session:
            path = browser_session.get("tmp_path")
        if path:
            self.addCleanup(Path(path).unlink, missing_ok=True)
        return response

    def header_check(self, client, schema="lvapdbf", header="auto"):
        return client.post("/csv/header-check", json={"schema": schema, "header": header})

    def run_import(self, client, header="auto", *, text_spaces=None):
        response = client.post("/import", json={"tables": ["MSHHKP"], "schemas": {"MSHHKP": "lvapdbf"},
                                                "header": header, "text_spaces": text_spaces})
        self.assertEqual(response.status_code, 202)
        job_id = response.get_json()["job_id"]
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            snapshot = client.get(f"/import/status/{job_id}").get_json()
            if snapshot["state"] in {"done", "failed"}:
                break
            time.sleep(0.01)
        return snapshot

    def test_tabs_split_values_and_quoted_values_keep_their_tabs(self):
        raw = '1\ta,b,c.pdf\t3\n\n2\t"memo\twith tab"\t"say ""hi"""\n'.encode("cp932")
        self.assertEqual(delimited.parse_delimited(raw, "\t"),
                         [(1, ["1", "a,b,c.pdf", "3"]), (3, ["2", "memo\twith tab", 'say "hi"'])])

    def test_what_csv_to_tsv_writes_is_read_back_exactly(self):
        values = ["06800", "→\t8885008400920。\t\tマ", 'a "b".pdf', "a,b,c.pdf", " ", ""]
        line = delimited._tsv_line(values)
        self.assertEqual(delimited.parse_delimited(line.encode("utf-8"), "\t"), [(1, values)])
        # The comma CSV reader is unchanged.
        self.assertEqual(delimited.parse_delimited(b'1,"a,b.pdf",3\n'), [(1, ["1", "a,b.pdf", "3"])])

    def test_preview_reports_header_and_rows_with_the_wrong_number_of_values(self):
        connection = FakeConnection(metadata=METADATA)
        raw = "1\ta,b.pdf\t3\n2\tx.pdf\n3\ty.pdf\t4\textra\n".encode()
        client = importer.app.test_client()
        p1, p2, p3 = self.patched(connection)
        with p1, p2, p3:
            upload = self.upload(client, raw, "MSHHKP (1).tsv").get_json()
            scan = client.post("/scan", json={"sheet": "MSHHKP"}).get_json()
            data = self.header_check(client).get_json()
            self.upload(client, b"CODE\tFILE_NAME\tOTHER\n1\ta.pdf\tz\n")
            header = self.header_check(client).get_json()
            no_schema = self.header_check(client, schema="")
            wrong = self.upload(client, raw, "MSHHKP.txt")
        self.assertEqual((upload["kind"], upload["format"], upload["sheets"]), ("csv", "tsv", ["MSHHKP"]))
        self.assertEqual(scan["format"], "tsv")
        self.assertEqual((data["table"], data["records"], data["table_columns"], data["header"], data["format"]),
                         ("MSHHKP", 3, 3, False, "tsv"))
        self.assertEqual([(m["line"], m["cells"]) for m in data["mismatched"]], [(2, 2), (3, 4)])
        self.assertEqual((header["header"], header["records"], header["check"]["unknown"]),
                         (True, 1, ["OTHER"]))
        self.assertEqual(no_schema.status_code, 400)
        self.assertEqual(wrong.status_code, 400)

    def test_import_replaces_rows_and_offers_sql_download(self):
        connection = FakeConnection(metadata=METADATA)
        raw = ("CODE\tFILE_NAME\tQTY\r\n1\t 熱衝撃試験（1-08,2-08と併用).pdf  \t3\r\n2\t \t\r\n"
               '3\t"→\t8885"\t4\r\n').encode("cp932")
        client = importer.app.test_client()
        p1, p2, p3 = self.patched(connection)
        with p1, p2, p3:
            self.assertEqual(self.upload(client, raw).status_code, 200)
            snapshot = self.run_import(client)
            self.assertEqual(snapshot["state"], "done")
            result = snapshot["results"][0]
            self.assertEqual((result["name"], result["status"], result["schema"]),
                             ("MSHHKP", "ok", "lvapdbf"))
            self.assertIn("3 rows inserted", result["message"])
            self.assertIn("header row found", result["message"])
            download = client.get(snapshot["sql_download_url"])
            sql = download.data.decode("utf-8-sig")
            download.close()
        self.assertEqual(connection.committed, [("1", " 熱衝撃試験（1-08,2-08と併用).pdf", "3"),
                                                ("2", None, None), ("3", "→\t8885", "4")])
        self.assertIn("N' 熱衝撃試験（1-08,2-08と併用).pdf'", sql)
        self.assertIn("(N'2', NULL, NULL),", sql)
        self.assertTrue(any(s.startswith("TRUNCATE") for s in connection.statements))

    def test_csv_and_tsv_imports_can_keep_trailing_spaces(self):
        for ext, delimiter in (("csv", ","), ("tsv", "\t")):
            with self.subTest(extension=ext):
                connection = FakeConnection(metadata=METADATA)
                raw = delimiter.join(("1", " file.pdf  ", " ")).encode()
                client = importer.app.test_client()
                p1, p2, p3 = self.patched(connection)
                with p1, p2, p3:
                    self.assertEqual(self.upload(client, raw, f"MSHHKP.{ext}").status_code, 200)
                    snapshot = self.run_import(client, text_spaces="keep")
                    self.assertEqual(snapshot["results"][0]["status"], "ok")
                    with client.get(snapshot["sql_download_url"]) as download:
                        sql = download.data.decode("utf-8-sig")
                self.assertEqual(connection.committed, [("1", " file.pdf  ", " ")])
                self.assertIn("(N'1', N' file.pdf  ', N' ');", sql)

    def test_excel_upload_is_rejected(self):
        client = importer.app.test_client()
        response = self.upload(client, b"", "MDNNOP.xlsx")
        self.assertEqual(response.status_code, 400)
        self.assertIn(".csv or .tsv", response.get_json()["error"])

    def test_tsv_must_be_named_after_the_table(self):
        client = importer.app.test_client()
        p1, p2, p3 = self.patched(FakeConnection())
        with p1, p2, p3:
            response = self.upload(client, b"1\t2\n", "123.tsv")
        self.assertEqual(response.status_code, 400)
        self.assertIn("TSV file name must start with the table name", response.get_json()["error"])
        self.assertEqual(import_jobs.IMPORT_JOBS, {})


if __name__ == "__main__":
    unittest.main()
