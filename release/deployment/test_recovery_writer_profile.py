"""Exact signed Quote writer material and its isolated recovery dictionary."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import unittest

import recovery_writer_profile as writer


class WriterRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = writer.files(writer.SOURCE)
        fixed = writer.dictionary(writer.SOURCE)
        cls.rows = tuple((writer.SOURCE, f.path, f.mode, fixed[f.sha256]) for f in cls.files)
        manifest = json.loads((Path(__file__).parent / "writer_profile/d3d25f59.json").read_bytes())
        cls.names = tuple((writer.SOURCE, query, b"".join(p.encode() + b"\0" for p in group))
                          for query, group in zip(writer.NAMESPACE_QUERIES, manifest["names"], strict=True))

    def test_exact_source_and_literal_names(self):
        writer.validate(writer.SOURCE, self.rows, self.names)
        self.assertEqual([v[2].count(b"\0") for v in self.names], [1088,43,0])
        self.assertEqual([sha256(v[2]).hexdigest() for v in self.names],
            ["1f3e248964c37d654a47de96dc2e17f120b1958ebefc0b3ab64d3ecddfa8bb63",
             "22e8f3ee8045a17311707910852ad1672e6e3235a3648f0dd02bf37410d6ffa9",
             "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"])
        self.assertEqual(sum(len(item[-1]) for item in self.rows), 1765502)
        self.assertIn("release/compat/proof.py", [item.path for item in self.files])
        self.assertEqual(sum(item.path.startswith("release/compat/") for item in self.files), 9)
        with self.assertRaises(TypeError):
            writer.dictionary(writer.SOURCE)["extra"] = b""

    def test_wrong_identity_and_missing_or_substituted_file(self):
        other = "6b652552fbe8abecda6ed6eb796d25fcb2d6abea"
        original = self.rows[0]
        for fn in (writer.files, writer.dictionary):
            with self.assertRaises(writer.InvalidWriterProfile):
                fn(other)
        for rows in (self.rows[:-1], (self.rows[1],) + self.rows[1:], tuple(reversed(self.rows)),
                     ((other,*original[1:]),*self.rows[1:]),
                     ((*original[:2],"100755",original[3]),*self.rows[1:]),
                     ((*original[:3],original[3][:-1]+b"!"),*self.rows[1:])):
            with self.assertRaises(writer.InvalidWriterProfile):
                writer.validate(writer.SOURCE, rows, self.names)
        with self.assertRaises(writer.InvalidWriterProfile):
            writer.validate(other, self.rows, self.names)
        with self.assertRaises(writer.InvalidWriterProfile):
            replace(self.files[0], oid="0"*40).validate(original[3])

    def test_query_and_listing_order_and_content(self):
        source, query, raw = self.names[0]
        names = raw.split(b"\0")
        for first in ((source,query,raw[:-1]),(source,query,raw+b"new\0"),
                      (source,query,b"\0".join([names[1],names[0],*names[2:]])),(source,query,b"\0".join(names[1:])),
                      (source,tuple(reversed(query)),raw),("0"*40,query,raw)):
            with self.assertRaises(writer.InvalidWriterProfile):
                writer.validate(source, self.rows, (first,*self.names[1:]))
        with self.assertRaises(writer.InvalidWriterProfile):
            writer.validate(source, self.rows, self.names[:-1])
        with self.assertRaises(writer.InvalidWriterProfile):
            writer.validate(source, self.rows, (*self.names[:2],(source,self.names[2][1],b"package-lock.json\0")))


if __name__ == "__main__":
    unittest.main()
