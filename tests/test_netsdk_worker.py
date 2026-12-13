"""Offline C ABI and process tests for the one-request NetSDK helper."""

import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import netsdk_worker as worker


# A synthetic library that exports only the vendor's public C signatures. It has
# no socket code. Deliberately print a fake secret to test worker pipe isolation.
STUB = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef int64_t H;
typedef uint32_t U;
typedef uintptr_t Tag;
typedef struct {U y,m,d,h,i,s;} T;
typedef struct {U ch; char file[124]; U frames,size; T start,end; U disk,cluster;
 uint8_t kind,important,hint,stream;} R;
typedef struct {unsigned char sn[48];int a,b,c,d,channels; unsigned char limit,left,res[2];
 int lock; char tail[24];} Dev;
_Static_assert(sizeof(T)==24 && sizeof(R)==196 && sizeof(Dev)==100, "fixture ABI");
_Static_assert(offsetof(R,start)==136 && offsetof(R,kind)==192, "record layout");
typedef void (*Disconnected)(H,char*,int,Tag);
typedef void (*Progress)(H,U,U,int,R,Tag);
static H LOGIN=0x1012345678LL, TRANSFER=0x2012345678LL;
static int tries=0;
static void trace(const char* s){ FILE* f=fopen(getenv("VISOR_STUB_TRACE"),"a"); if(f){fprintf(f,"%s\n",s);fclose(f);} }
static int mode(const char*s){ return strcmp(getenv("VISOR_STUB_MODE"),s)==0;}
int CLIENT_Init(Disconnected d, Tag user){trace("init");return d!=NULL;}
void CLIENT_SetConnectTime(int t,int n){tries=n;}
U CLIENT_GetLastError(void){
 if(mode("zero_after_page") || mode("zero_before_page") || mode("photo_confirm_zero") || mode("photo_confirm_end"))return 0;
 if(mode("denied_count"))return 0x80000019;
 return mode("no_result")?0x80000018:0x8000004F;
}
H CLIENT_LoginEx2(const char*ip,unsigned short port,const char*u,const char*pwd,int tcp,void* cap,Dev*dev,int*err){
 trace("login"); fprintf(stderr,"private-runtime-message"); fprintf(stdout,"private-runtime-message");fflush(NULL);
 if (!strcmp(pwd,"test-password") && !strcmp(ip,"fixture.invalid") && port==37777 && cap==NULL && !tcp && tries==1 && !mode("auth")) {
 dev->channels=1;return LOGIN; }
 *err=1;return 0;
}
int CLIENT_QueryRecordFile(H h,int channel,int type,T*start,T*end,
 char* card,R*rows,int bytes,int*count,int wait,int biste){
 trace("query");
 if(h!=LOGIN || channel!=1 || type || card || bytes%sizeof(R) || biste || wait<=0)return 0;
 if(mode("unsupported") || mode("no_result"))return 0;
 if(mode("empty")){*count=0;return 1;}
 if(mode("bad_count")){*count=bytes/sizeof(R)+1;return 1;}
 int n=(mode("saturate") && end->s>start->s+2)?bytes/sizeof(R):1;
 *count=n;
 for(int i=0;i<n;i++){rows[i].ch=channel;strcpy(rows[i].file,"private-remote-filename");
 rows[i].start=*start;rows[i].end=*end;rows[i].kind=2;}
 return 1;
}
typedef struct {U size; int type; char card[256]; int trade; char amount[64];
 int err,count; char fields[4096], change[32];} cardq;
typedef struct {int event,objects[16],count; char reserved[512];} eventcond;
typedef struct {U size;void* dirs;int media,ch;T start,end;int events[256],cnt;uint8_t stream,pad[3];
 int flags[128],fc;cardq card;int uc;char users[512];int order,bytime,combine;eventcond conditions[16];
 int nc,utc;T utcstart,utcend;} query;
typedef struct {U size;int ch;T start,end;U length;uint8_t media,drive,part,stream;U cluster;
 char path[260];int events[256],cnt,flags[128],fc;U driveEx;char syn[512];int max,min,summaries;
 char summary[32][832];int64_t length64;U frames;int state;char dir[256],thumb[260];
 int utc;T utcstart,utcend;int nkeys;char keys[8][64];} media;
_Static_assert(sizeof(query)==16016 && offsetof(query,events)==72, "query file ABI");
_Static_assert(sizeof(media)==30128 && offsetof(media,events)==328, "media file ABI");
static int cursor;
static int filtered;
static int photos;
static T when1,when2;
H CLIENT_FindFileEx(H h,int type,query*q,void*r,int wait){
 filtered=q->cnt!=0;photos=q->media==1;trace(photos?"find-photo":filtered?"find":"find-all");
 if(h!=LOGIN||type!=4||r||q->size!=sizeof(query)||q->ch!=1||q->dirs
    ||(filtered && (q->cnt!=2||q->events[0]!=0x279||q->events[1]!=0x215))
    ||(!filtered && (q->events[0]||q->events[1]))||(q->media!=0&&!photos)||wait<1||wait>4000
    ||(photos && (filtered || !q->bytime || q->fc || q->ch!=1))
    ||mode("unsupported")||mode("no_result"))return 0;
 when1=q->start;when2=q->end;cursor=0;return TRANSFER;
}
int CLIENT_GetTotalFileCount(H h,int* value,void* reserved,int wait){
 trace("count");
 if(h!=TRANSFER || !value || reserved || wait<1 || wait>4000)return 0;
 if(mode("known_zero")){*value=0;return 1;}
 if(mode("known_total")){*value=7;return 1;}
 if(mode("early_end")){*value=9;return 1;}
 if(mode("photo_confirm_zero")||mode("photo_broken_zero")){*value=0;return 1;}
 if(mode("photo_confirm_end")){*value=3;return 1;}
 if(filtered && !strncmp(getenv("VISOR_STUB_MODE"),"fallback_",9)){*value=0;return 1;}
 return 0;
}
int CLIENT_FindNextFileEx(H h,int num,media*out,int bytes,void*r,int wait){
 trace("next");
 if(h!=TRANSFER||num!=1||out->size!=sizeof(media)||bytes!=sizeof(media)||r||wait<1||wait>4000||mode("page_error"))return -1;
 if(mode("zero_before_page") || (mode("zero_after_page") && cursor==1))return -1;
 if(!filtered && mode("fallback_error"))return -1;
 if(photos){
    if(mode("photo_confirm_zero") || mode("photo_broken_zero") || (mode("photo_confirm_end")&&cursor==3))return -1;
    if(mode("photo_empty") || cursor>=3)return 0;
    out->media=1;out->ch=1;out->start=when1;out->length64=6;
    strcpy(out->path,cursor==1?"private-remote-filename-b.jpeg":"/mnt/private-remote-filename.jpg");
    if(mode("photo_mixed") && cursor==2)strcpy(out->path,"https://private.invalid/test.jpg");
    if(mode("photo_wrongchannel"))out->ch=3;
    if(mode("photo_wrongtype"))out->media=2;
    if(mode("photo_wrongdate"))out->start.y--;
    if(mode("photo_moved"))strcpy(out->path,"/mnt/private-remote-filename-moved.jpg");
    if(mode("photo_oversize"))out->length64=8*1024*1024+1;
    if(mode("photo_reused") && cursor==2)out->start.s++;
    if(mode("photo_later"))out->start.s++;
    cursor++;return 1;
 }
 if(mode("empty")||(cursor==7 && !mode("fallback_long")))return 0;
 out->start=when1;out->end=when2;out->ch=1;out->media=2;
 strcpy(out->path,"private-remote-filename");out->cnt=1;
 out->events[0]=(cursor==0)?0x215:0x279;
 if(cursor==1){out->media=1;out->start.s++;memset(&out->end,0,sizeof(T));}
 if(cursor==2){out->events[0]=0x27a;} /* Vehicle SMD */
 if(cursor==3){out->events[0]=0x09;} /* EVENT_IVS_MOVEDETECTION */
 if(cursor==4){out->ch=7;} /* Authentication covered one channel only */
 if(cursor==5){out->cnt=0;} /* Generic alarm, no per-file metadata */
 if(cursor==6){out->ch=1;} /* Duplicate tagged clip */
 if(mode("unclassified"))out->cnt=0;
 if(mode("other"))out->events[0]=0x27a;
 if(mode("fallback_motion")){out->cnt=1;out->events[0]=0x09;}
 if(mode("fallback_no_tags"))out->cnt=0;
 if(mode("fallback_unset")){out->cnt=2;out->events[0]=0;out->events[1]=1;}
 if(mode("bad_events"))out->cnt=257;
 cursor++;
 return 1;
}
int CLIENT_FindCloseEx(H h){trace("closefind");return h==TRANSFER;}
typedef struct {U size;const char*name,*destination;} photo_in;
typedef struct {U size,cap;void*buffer;U received;unsigned char res[4];} photo_out;
_Static_assert(sizeof(photo_in)==24 && sizeof(photo_out)==24 && offsetof(photo_out, received)==16,"photo ABI");
int CLIENT_DownloadRemoteFile(H h, photo_in *a, photo_out *b,int wait){
 trace("getphoto");
 if(h!=LOGIN || a->size!=sizeof(*a) || b->size!=sizeof(*b) || !a->name || !a->destination
    || b->cap!=8388608 || b->received || !b->buffer || wait<1 || wait>8000
    || strcmp(a->name,"/mnt/private-remote-filename.jpg"))return 0;
 unsigned char jpeg[]={255,216,255,0,255,217};
 if(mode("photo_bad_image"))jpeg[0]=2;
 if(mode("photo_bad_size")){b->received=b->cap+1;return 1;}
 if(mode("photo_disk")){
    FILE*f=fopen(a->destination,"wb");if(!f)return 0;
    fwrite(jpeg,1,sizeof(jpeg),f);fclose(f);return 1;
 }
 memcpy(b->buffer,jpeg,sizeof(jpeg));b->received=sizeof(jpeg);return 1;
}
H CLIENT_DownloadByTimeEx(H h,int ch,int type,T*a,T*b,const char*path,
 Progress cb,Tag u,void*data,Tag dat,void*extra){
 if(h!=LOGIN || ch!=1 || type || !cb || data || dat || extra)return 0;
 FILE*f=fopen(path,"wb");if(!f)return 0;
 if(!mode("empty")){fputs("DHAVsynthetic",f);}fclose(f);
 trace("download");
 R r={0}; strcpy(r.file,"private-remote-filename");
 cb(TRANSFER,20,10,0,r,u);
 if(!mode("wait"))cb(TRANSFER,20,mode("write_fail")?0xfffffffe:0xffffffff,0,r,u);
 return TRANSFER;
}
int CLIENT_StopDownload(H transfer){trace("stop");return transfer==TRANSFER;}
int CLIENT_Logout(H h){trace("logout");return h==LOGIN;}
void CLIENT_Cleanup(void){trace("cleanup");}
"""


class NetSDKValidationTest(unittest.TestCase):
    def test_people_fallback_shares_exact_deadline(self):
        empty = (dict(ok=True, rows=[], truncated=False), 0)
        with patch.object(worker, "_people_index", return_value=empty) as index:
            with patch.object(worker.time, "monotonic", side_effect=[3.0]):
                worker._people(None, 5, {}, None, None)
        first, second = (call.args for call in index.call_args_list)
        self.assertEqual(first[:6], second[:6])
        self.assertEqual(first[5], 51.0)
        self.assertEqual(first[6], worker._HUMAN_EVENTS)
        self.assertEqual(second[6:], ((), 48))

    def test_documented_layout(self):
        self.assertEqual(C.sizeof(worker.NetTime), 24)
        self.assertEqual(C.sizeof(worker.RecordInfo), 196)
        self.assertEqual(worker.RecordInfo.start.offset, 136)
        self.assertEqual(worker.RecordInfo.kind.offset, 192)
        self.assertEqual(C.sizeof(worker.DeviceInfo), 100)

    def test_rejects_malformed_input_before_loading_a_library(self):
        valid = dict(
            operation="list",
            host="fixture.invalid",
            username="name",
            password="sample",
            port=37777,
            channel=1,
            start="2026-11-01 01:00:00",
            end="2026-11-01 02:00:00",
            runtime="/example",
        )
        for edits in (
            {"host": "rtsp://user@camera"},
            {"port": True},
            {"channel": 0},
            {"start": valid["end"]},
            {"output": "unused"},
            {"runtime": "relative"},
            {"password": "bad\x00str"},
            {"extra": "field"},
        ):
            with self.subTest(keys=tuple(edits)), self.assertRaises(ValueError):
                worker._validate(dict(valid, **edits))
        with self.assertRaises(ValueError):
            worker._unique_pairs([("x", 1), ("x", 2)])

    def test_replay_modes_only_accept_supported_rates_and_bounded_intervals(self):
        request = dict(host="fixture.invalid", username="reader", password="sample", port=37777,
                       channel=1, start="2026-12-01 12:00:00", runtime="/example", output="/clip")
        for op, maximum in (("replay", "12:02:00"), ("stream", "12:10:00")):
            good = dict(request, operation=op, rate=4, end="2026-12-01 " + maximum)
            self.assertEqual(worker._validate(good)["rate"], 4)
            for edits in ({"end": "2026-12-01 12:10:01"}, {"rate": True}, {"rate": 8}):
                with self.subTest(op=op, edits=edits), self.assertRaises(ValueError):
                    worker._validate(dict(good, **edits))


@unittest.skipUnless(
    os.name == "posix" and shutil.which("cc"),
    "requires a C compiler for the offline ABI fixture",
)
class NetSDKNativeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = cls.enterClassContext(tempfile.TemporaryDirectory())
        runtime = Path(cls.tmp)
        cls.worker = Path(worker.__file__).resolve()
        src = runtime / "fake.c"
        src.write_text(STUB)
        subprocess.run(
            [
                "cc",
                "-std=c11",
                ("-dynamiclib" if sys.platform == "darwin" else "-shared"),
                "-fPIC",
                str(src),
                "-o",
                str(runtime / "libdhnetsdk.so"),
            ],
            capture_output=True,
            check=True,
            timeout=30,
        )

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.trace = self.work / "trace"
        self.output = self.work / "clip.dav"
        self.base = dict(
            operation="list",
            runtime=self.tmp,
            host="fixture.invalid",
            username="fixture-user",
            password="test-password",
            port=37777,
            channel=2,
            start="2026-11-01 18:00:10",
            end="2026-11-01 18:00:16",
        )

    def launch(self, mode, operation="list", **values):
        req = dict(self.base, operation=operation)
        if operation in ("download", "snapshot"):
            req["output"] = str(self.output)
        req.update(values)
        env = dict(os.environ, VISOR_STUB_MODE=mode, VISOR_STUB_TRACE=str(self.trace))
        p = subprocess.Popen(
            [sys.executable, str(self.worker)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        p.stdin.write(json.dumps(req).encode())
        p.stdin.close()
        p.stdin = None
        self.addCleanup(self.cleanup_process, p)
        return p

    @staticmethod
    def cleanup_process(p):
        if p.poll() is None:
            p.kill()
            p.communicate(timeout=5)

    def result(self, p):
        out, err = p.communicate(timeout=8)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(err, b"")
        for secret in (
            b"private-runtime-message",
            b"private-remote-filename",
            b"test-password",
            b"fixture.invalid",
            str(self.work).encode(),
        ):
            self.assertNotIn(secret, out)
        return json.loads(out)

    def test_catalog_preserves_64bit_handle_and_record_abi_and_closes(self):
        r = self.result(self.launch("rows"))
        self.assertEqual(
            r,
            dict(
                ok=True,
                truncated=False,
                rows=[
                    dict(
                        start=self.base["start"],
                        end=self.base["end"],
                        kind="Movimiento",
                    )
                ],
            ),
        )
        self.assertEqual(
            self.trace.read_text().splitlines(),
            ["init", "login", "query", "logout", "cleanup"],
        )

    def test_list_splits_a_saturated_window_and_deduplicates(self):
        r = self.result(self.launch("saturate"))
        self.assertTrue(r["ok"])
        self.assertFalse(r["truncated"])
        self.assertGreater(len(r["rows"]), 1)
        self.assertEqual(
            len(r["rows"]), len({(t["start"], t["end"]) for t in r["rows"]})
        )
        self.assertGreater(self.trace.read_text().splitlines().count("query"), 1)

    def test_denied_login_has_no_retry_and_no_logout(self):
        self.assertEqual(self.result(self.launch("auth"))["code"], "auth")
        self.assertEqual(
            self.trace.read_text().splitlines(), ["init", "login", "cleanup"]
        )

    def test_empty_catalog_and_unsupported_operation_differ(self):
        self.assertEqual(self.result(self.launch("empty"))["rows"], [])
        self.assertEqual(self.result(self.launch("no_result"))["rows"], [])
        self.assertEqual(self.result(self.launch("unsupported"))["code"], "unsupported")
        self.assertFalse(self.result(self.launch("bad_count"))["ok"])

    def test_download_by_time_completion_and_permissions(self):
        self.output.touch()
        self.assertEqual(self.result(self.launch("rows", "download")), {"ok": True})
        self.assertEqual(self.output.read_bytes(), b"DHAVsynthetic")
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            self.trace.read_text().splitlines(),
            ["init", "login", "download", "stop", "logout", "cleanup"],
        )

    def test_provider_failure_and_empty_recording_leave_no_file(self):
        for mode, code in (("write_fail", "output"), ("empty", "no_video")):
            with self.subTest(mode=mode):
                r = self.result(self.launch(mode, "download"))
                self.assertEqual(r["code"], code)
                self.assertFalse(self.output.exists())
                self.assertEqual(
                    self.trace.read_text().splitlines()[-3:],
                    ["stop", "logout", "cleanup"],
                )

    def test_refuses_to_clobber_an_existing_file_or_symlink(self):
        self.output.write_bytes(b"original")
        self.assertEqual(self.result(self.launch("rows", "download"))["code"], "output")
        self.assertEqual(self.output.read_bytes(), b"original")
        self.output.unlink()
        other = self.work / "original"
        other.touch()
        self.output.symlink_to(other)
        self.assertEqual(self.result(self.launch("rows", "download"))["code"], "output")
        self.assertFalse(self.trace.exists())

    def test_cancel_download_stops_before_logout_and_removes_partial_file(self):
        p = self.launch("wait", "download")
        deadline = time.monotonic() + 5
        while not self.trace.exists() or "download" not in self.trace.read_text():
            if time.monotonic() > deadline:
                self.fail("synthetic download did not start")
            time.sleep(0.01)
        p.send_signal(signal.SIGTERM)
        r = self.result(p)
        self.assertEqual(r["code"], "cancelled")
        self.assertFalse(self.output.exists())
        self.assertEqual(
            self.trace.read_text().splitlines()[-3:], ["stop", "logout", "cleanup"]
        )

    def test_people_requires_an_explicit_event_and_does_not_report_image_or_video_paths(
        self,
    ):
        r = self.result(self.launch("rows", "people"))
        self.assertEqual(
            r,
            dict(
                ok=True,
                rows=[
                    dict(
                        kind="Persona",
                        source="recording",
                        start=self.base["start"],
                        end=self.base["end"],
                    ),
                    dict(
                        kind="Persona",
                        source="snapshot",
                        start="2026-11-01 18:00:11",
                        end="2026-11-01 18:00:11",
                    ),
                ],
                truncated=False,
            ),
        )
        trace = self.trace.read_text().splitlines()
        self.assertEqual(trace[:3], ["init", "login", "find"])
        self.assertEqual(trace[-3:], ["closefind", "logout", "cleanup"])
        self.assertNotIn("download", trace)
        self.assertEqual(trace.count("login"), 1)

    def test_people_empty_catalog_and_unverified_or_other_events_remain_distinct(self):
        for mode in ("no_result", "empty", "other"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    self.result(self.launch(mode, "people")),
                    dict(ok=True, rows=[], truncated=False),
                )
        self.assertEqual(
            self.result(self.launch("unclassified", "people"))["code"], "unsupported"
        )

    def test_people_closes_search_on_malformed_response_and_acquisition_error(self):
        for mode in ("page_error", "bad_events"):
            with self.subTest(mode=mode):
                result = self.result(self.launch(mode, "people"))
                self.assertFalse(result["ok"])
                if mode == "page_error":
                    self.assertEqual(result["sdk_status"], 0x8000004F)
                else:
                    self.assertNotIn("sdk_status", result)
                self.assertEqual(
                    self.trace.read_text().splitlines()[-3:],
                    ["closefind", "logout", "cleanup"],
                )

    def test_unfiltered_file_metadata_fallback(self):
        for mode, expected, truncated in (
            ("fallback_human", 2, False),
            ("fallback_motion", 0, False),
            ("fallback_long", 2, True),
        ):
            with self.subTest(mode=mode):
                self.trace.write_text("")
                result = self.result(self.launch(mode, "people"))
                self.assertTrue(result["ok"])
                self.assertEqual(len(result["rows"]), expected)
                self.assertIs(result["truncated"], truncated)
                trace = self.trace.read_text().splitlines()
                self.assertEqual(
                    trace[:6],
                    ["init", "login", "find", "count", "closefind", "find-all"],
                )
                self.assertEqual(trace[-3:], ["closefind", "logout", "cleanup"])
                self.assertEqual(trace.count("login"), 1)
                self.assertNotIn("download", trace)
                self.assertLessEqual(trace.count("next"), 48)
        for mode, expected in (
            ("fallback_no_tags", "unsupported"),
            ("fallback_unset", "unsupported"),
            ("fallback_error", "unsupported"),
        ):
            with self.subTest(mode=mode):
                result = self.result(self.launch(mode, "people"))
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], expected)
                self.assertEqual("sdk_status" in result, mode == "fallback_error")

    def test_people_known_counts_and_uncertain_end_of_index(self):
        for mode, pages, count, clipped in (
            ("known_zero", 0, 0, False),
            ("known_total", 7, 2, False),
            ("early_end", 8, 2, True),
            ("zero_after_page", 2, 1, True),
        ):
            with self.subTest(mode=mode):
                self.trace.write_text("")
                result = self.result(self.launch(mode, "people"))
                self.assertTrue(result["ok"])
                self.assertEqual(len(result["rows"]), count)
                self.assertIs(result["truncated"], clipped)
                self.assertNotIn("sdk_status", result)
                self.assertEqual(
                    self.trace.read_text().splitlines().count("next"), pages
                )
        result = self.result(self.launch("zero_before_page", "people"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["sdk_status"], 0)
        self.trace.write_text("")
        result = self.result(self.launch("denied_count", "people"))
        self.assertEqual(result["code"], "auth")
        self.assertEqual(result["sdk_status"], 0x80000019)
        self.assertNotIn("next", self.trace.read_text().splitlines())

    def photo_token(self, path, **overrides):
        data = dict(self.base, **overrides)
        parts = (
            "visor-jpeg-v1",
            data["host"],
            str(data["port"]),
            str(data["channel"]),
            data["start"],
        )
        return hashlib.sha256(
            b"\0".join([v.encode("ascii") for v in parts] + [path])
        ).hexdigest()

    def test_snapshot_catalog_hashes_distinct_files_at_the_same_second(self):
        rows = self.result(self.launch("rows", "snapshots"))
        tokens = {
            self.photo_token(b)
            for b in (
                b"/mnt/private-remote-filename.jpg",
                b"private-remote-filename-b.jpeg",
            )
        }
        self.assertEqual(
            rows,
            dict(
                ok=True,
                rows=[dict(time=self.base["start"], token=t) for t in sorted(tokens)],
                truncated=False,
            ),
        )
        self.assertEqual(
            self.trace.read_text().splitlines(),
            [
                "init",
                "login",
                "find-photo",
                "count",
                "next",
                "next",
                "next",
                "next",
                "closefind",
                "logout",
                "cleanup",
            ],
        )
        self.assertTrue(
            self.result(self.launch("photo_mixed", "snapshots"))["truncated"]
        )
        for mode in ("photo_wrongtype", "photo_wrongchannel", "photo_wrongdate"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    self.result(self.launch(mode, "snapshots"))["code"], "unsupported"
                )
        self.assertEqual(
            self.result(self.launch("photo_empty", "snapshots")),
            dict(ok=True, rows=[], truncated=False),
        )

    def test_snapshot_native_private_file_or_buffer_are_verified_and_disposed(self):
        token = self.photo_token(b"/mnt/private-remote-filename.jpg")
        for mode in ("photo_disk", "rows"):
            with self.subTest(mode=mode):
                self.trace.write_text("")
                self.output.touch()
                self.assertEqual(
                    self.result(self.launch(mode, "snapshot", token=token)),
                    dict(ok=True),
                )
                self.assertEqual(
                    self.output.read_bytes(), bytes((255, 216, 255, 0, 255, 217))
                )
                self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
                self.output.unlink()
                self.assertEqual(
                    self.trace.read_text().splitlines(),
                    [
                        "init",
                        "login",
                        "find-photo",
                        "count",
                        "next",
                        "next",
                        "next",
                        "next",
                        "closefind",
                        "getphoto",
                        "logout",
                        "cleanup",
                    ],
                )
                self.assertEqual(list(self.work.glob(".visor-photo-*")), [])

    def test_snapshot_rechecks_token_and_limits_before_publishing(self):
        token = self.photo_token(b"/mnt/private-remote-filename.jpg")
        for mode, code, attempted in (
            ("photo_moved", "no_photo", False),
            ("photo_oversize", "output", False),
            ("photo_wrongchannel", "unsupported", False),
            ("photo_reused", "unsupported", False),
            ("photo_later", "no_photo", False),
            ("zero_after_page", "unsupported", False),
            ("photo_bad_image", "output", True),
            ("photo_bad_size", "output", True),
        ):
            with self.subTest(mode=mode):
                self.trace.write_text("")
                self.assertEqual(
                    self.result(self.launch(mode, "snapshot", token=token))["code"],
                    code,
                )
                self.assertEqual("getphoto" in self.trace.read_text(), attempted)
                self.assertFalse(self.output.exists())
                self.assertEqual(list(self.work.glob(".visor-photo-*")), [])
        self.trace.write_text("")
        self.assertEqual(
            self.result(self.launch("rows", "snapshot", token="/mnt/private.jpg"))[
                "code"
            ],
            "invalid",
        )
        self.assertEqual(self.trace.read_text(), "")
        self.output.write_bytes(b"keep this")
        self.assertEqual(
            self.result(self.launch("rows", "snapshot", token=token))["code"], "output"
        )
        self.assertEqual(self.output.read_bytes(), b"keep this")

    def test_jpeg_identity_binds_camera_channel_and_stamp(self):
        name = b"/mnt/private-remote-filename.jpg"
        for other in (
            {"host": "other.invalid"},
            {"port": 37778},
            {"channel": 1},
            {"start": "2026-11-01 18:00:11"},
        ):
            with self.subTest(field=tuple(other)):
                token = self.photo_token(name, **other)
                result = self.result(self.launch("rows", "snapshot", token=token))
                self.assertEqual(result["code"], "no_photo")
        result = self.result(self.launch("photo_reused", "snapshots"))
        self.assertTrue(result["truncated"])
        self.assertEqual(
            [r["token"] for r in result["rows"]],
            [self.photo_token(b"private-remote-filename-b.jpeg")],
        )
        token = self.photo_token(name, start="2026-11-01 18:00:11")
        self.assertEqual(
            self.result(self.launch("photo_reused", "snapshot", token=token))["code"],
            "unsupported",
        )
        self.assertNotIn("getphoto", self.trace.read_text())

    def test_jpeg_exhaustion_needs_independent_evidence(self):
        result = self.result(self.launch("photo_confirm_zero", "snapshots"))
        self.assertEqual(result, dict(ok=True, rows=[], truncated=False))
        result = self.result(self.launch("photo_confirm_end", "snapshots"))
        self.assertEqual(len(result["rows"]), 2)
        self.assertFalse(result["truncated"])
        for mode in ("zero_before_page", "photo_broken_zero"):
            with self.subTest(mode=mode):
                result = self.result(self.launch(mode, "snapshots"))
                self.assertFalse(result["ok"])
        result = self.result(self.launch("early_end", "snapshots"))
        self.assertTrue(result["truncated"])
        self.assertEqual(
            self.result(
                self.launch(
                    "early_end",
                    "snapshot",
                    token=self.photo_token(b"/mnt/private-remote-filename.jpg"),
                )
            )["code"],
            "unsupported",
        )

    def test_only_camera_jpeg_paths_are_accepted(self):
        for raw in (
            b"https://example/a.jpg",
            b"//server/a.jpg",
            b"ftp:a.jpg",
            b"../p.jpg",
            b"p/../p.jpg",
            b"/x/%2e%2e/p.jpg",
            b"file.jpg?x",
            b"p.jpg\x00/q.jpg",
            b"x\\..\\y.jpg",
            b"wrong.dav",
            b"a" * 256 + b".jpg",
        ):
            with self.subTest(path=raw):
                self.assertFalse(worker._photo_name(raw))
        self.assertTrue(worker._photo_name(b"/mnt/a/12:30:00.JPG"))
