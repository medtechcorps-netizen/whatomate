"""Offline transport checks for the staging diagnostic's authenticated component archives."""
import datetime as dt
import gzip
import io
import time
import unittest
from unittest import mock

import seed_job_archive as archive
import seed_job as seed
from test_seed_job import INSTALL
from test_stage_contract import data


class Body:
    def __init__(self, data, *, status=200, headers=()):
        self.input, self.status, self.headers = io.BytesIO(data), status, headers
    def getheaders(self):
        return self.headers
    def read1(self, n):
        return self.input.read(n)


class ArchiveTests(unittest.TestCase):
    def test_blob_tls_connection_receives_no_bearer_redirect_or_range(self):
        for name, response, accepted in (
                ("complete", Body(b"ok\n", headers=[("Content-Length","3")]), True),
                ("redirect", Body(b"",status=302), False),
                ("partial", Body(b"a",headers=[("Content-Range","bytes 0-0/2")]),False),
                ("lying length", Body(b"ok",headers=[("Content-Length","4")]),False),
                ("conflicting transfer", Body(b"x",headers=[("Content-Length","1"),("Transfer-Encoding","chunked")]),False),
                ("unknown encoding", Body(b"x",headers=[("Content-Encoding","br")]),False),
                ("oversize", Body(b"x"*9),False)):
            with self.subTest(case=name), mock.patch.object(archive.http.client,"HTTPSConnection") as factory:
                con=factory.return_value
                con.getresponse.return_value=response
                if accepted:
                    self.assertEqual(archive.download("/a?token=synthetic",8,time.monotonic()+10),(b"ok\n","identity"))
                else:
                    with self.assertRaises(seed.setup.Refused):
                        archive.download("/a?token=synthetic",8,time.monotonic()+10)
                self.assertEqual(factory.call_args.args,(archive.HOST,443))
                con.request.assert_called_once_with("GET","/a?token=synthetic",headers={"Accept-Encoding":"identity"})
                con.close.assert_called_once()

    def test_foreign_hosts_fragments_encoded_segments_and_userinfo_refused(self):
        valid = "https://"+archive.HOST+"/a/b/c/d?fixture=1"
        self.assertEqual(archive.archive_target(valid)[0],"/a/b/c/d")
        for bad in (valid.replace("https:","http:"),valid.replace(archive.HOST,"evil.invalid"),
                    valid.replace(archive.HOST,"user@"+archive.HOST),valid+"#data",valid.replace("/b/","/%2f/"),
                    valid.replace("/b/","/../"),valid.replace("/d?","/?"),valid.split("?")[0]):
            with self.subTest(url=bad), self.assertRaises(seed.setup.Refused):
                archive.archive_target(bad)

    def test_only_exact_authenticated_provider_endpoint_on_pinned_app(self):
        _,_,pins,target=data()
        client=seed.SeedClient(target,"synthetic-fixture-not-a-secret",expected_app_id_sha256=pins["app_id_sha256"],allow_put=False)
        path=client.deployment_path(INSTALL)+"/components/"+seed.NAME+"/logs?type=DEPLOY&follow=false"
        self.assertEqual(client._url(path),seed.common.API_ORIGIN+path)
        for bad in (path.replace("DEPLOY","RUN"),path.replace("false","true"),path.replace(seed.NAME,"other-job"),
                    path.replace(INSTALL,"bad"),path.replace(target["app_id"],INSTALL),path+"&tail_lines=1"):
            with self.subTest(path=bad),self.assertRaises((seed.setup.Refused,seed.common.ReleaseError)):
                client._url(bad)

    def test_truncated_gzip_duplicate_paths_and_untrusted_prefix_refuse_all(self):
        client=mock.Mock()
        window={"id":INSTALL,"opens":1,"stop_collection":int(time.time())+30}
        created=dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z")
        a="https://"+archive.HOST+"/a/b/c/d?test=1"
        header=created.encode()+b" service-noise\n"
        for name, links, body, encoding in (
                ("truncated gzip",[a],gzip.compress(header)[:-1],"gzip"),
                ("two gzip members",[a],gzip.compress(header)+gzip.compress(header),"gzip"),
                ("duplicate object",[a,a+"&a=2"],header,"identity"),
                ("unterminated archive",[a],header[:-1],"identity"),
                ("misleading marker",[a],created.encode()+b" message REREPLY_SEED_V1 test\n","identity"),
                ("oversized manifest",[a]*5,header,"identity")):
            with self.subTest(case=name),mock.patch.object(archive,"download",return_value=(body,encoding)):
                client.component_archives.return_value={"historic_urls":links}
                with self.assertRaises(seed.setup.Refused):
                    archive.reports(client,INSTALL,window,1,created,set())
