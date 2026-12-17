"""Pantau Fenomena Balikpapan - hanya memakai pustaka bawaan Python.

Aplikasi mengumpulkan berita Balikpapan dari Google News, menyimpannya di berita.json,
dan memperbaruinya sendiri selama jendela aplikasi terbuka.
"""
import datetime as dt
import html
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("PORT", 8765))
AWAN = "PORT" in os.environ  # dijalankan di hosting: terbuka untuk umum lewat alamat dari hosting
SELANG_MENIT = 30
# Berita dikumpulkan sejak tanggal ini. Ubah ke tanggal lebih awal bila perlu riwayat lebih panjang;
# pada saat aplikasi dibuka lagi, riwayat yang kurang akan dilengkapi sendiri.
MULAI_ARSIP = dt.date(2026, 9, 1)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"
WITA = dt.timezone(dt.timedelta(hours=8))
FOLDER = Path(__file__).resolve().parent
ARSIP = FOLDER / "berita.json"

# Berita dianggap soal Balikpapan bila judul, ringkasan, atau alamat halamannya menyebut ini.
TEMPAT = re.compile(r"balikpapan|sepinggan|kariangau|karang joang|teritip|lamaru|klandasan", re.I)

TOPIK = {
    "Kemiskinan": ["kemiskinan", "miskin", "bansos", "bantuan sosial", "daya beli", "sembako",
                   "harga pangan", "inflasi", "stunting", "pasar murah", "subsidi"],
    "Ketenagakerjaan": ["tenaga kerja", "lowongan", "PHK", "pengangguran", "upah", "UMK", "UMP",
                        "buruh", "pekerja", "karyawan", "pelatihan kerja", "job fair"],
    "Ketahanan Sosial": ["ketahanan sosial", "konflik", "kriminal", "pencurian", "narkoba", "sabu",
                         "banjir", "longsor", "kebakaran", "kekerasan", "pengeroyokan",
                         "gotong royong", "tawuran"],
}

# Urutan dan nama mengikuti sheet template fenomena.
SEKTOR = {
    "A1. Pertanian dan Peternakan": ["petani", "panen", "pertanian", "perkebunan", "peternak", "hortikultura"],
    "A2. Kehutanan": ["kehutanan", "hutan", "kayu"],
    "A3. Perikanan": ["nelayan", "perikanan", "tambak", "ikan"],
    "B. Pertambangan dan Penggalian": ["tambang", "batu bara", "batubara", "migas", "galian"],
    "C1. Industri Makanan dan Minuman": ["industri makanan", "UMKM makanan", "pabrik minuman", "olahan"],
    "C2. Industri Pengolahan": ["industri pengolahan", "pabrik", "kilang", "manufaktur"],
    "C3. Industri Tekstil dan Pakaian": ["tekstil", "konveksi", "penjahit", "batik"],
    "C4. Industri Elektronika": ["industri elektronik", "perakitan elektronik"],
    "C5. Industri Kertas": ["industri kertas", "percetakan"],
    "D. Listrik dan Gas": ["listrik", "PLN", "elpiji", "LPG", "gas bumi"],
    "E. Air, Sampah, Daur Ulang": ["PDAM", "PTMB", "air bersih", "sampah", "daur ulang"],
    "F. Konstruksi": ["proyek", "konstruksi", "kontraktor", "pembangunan"],
    "G1. Bengkel dan Dealer": ["dealer", "bengkel"],
    "G2. Toko dan Ritel": ["supermarket", "minimarket", "ritel", "toko"],
    "G3. Pasar dan Kaki Lima": ["pedagang", "PKL", "kaki lima", "pasar"],
    "H1. Angkutan Darat": ["angkutan", "bus", "ojek", "sopir"],
    "H2. Angkutan Laut": ["pelabuhan", "kapal", "pelayaran"],
    "H3. Angkutan Udara": ["bandara", "penerbangan", "maskapai"],
    "I1. Hotel dan Penginapan": ["hotel", "penginapan", "okupansi"],
    "I2. Restoran dan Kedai": ["restoran", "kafe", "warung", "kuliner"],
    "J. Penerbitan dan Penyiaran": ["penyiaran", "perusahaan media", "penerbitan"],
    "K. Telekomunikasi dan TI": ["telekomunikasi", "internet", "digital"],
    "L. Keuangan dan Asuransi": ["perbankan", "bank", "koperasi", "kredit", "asuransi"],
    "M. Real Estate": ["perumahan", "properti", "real estate"],
    "NO. Jasa Profesional dan Perusahaan": ["jasa konsultan", "outsourcing", "agen perjalanan"],
    "P. Pemerintahan": ["ASN", "PPPK", "honorer", "pemkot"],
    "Q. Pendidikan": ["sekolah", "guru", "siswa", "kampus"],
    "R. Kesehatan dan Sosial": ["rumah sakit", "puskesmas", "tenaga kesehatan", "posyandu"],
    "STUV. Jasa Lainnya": ["salon", "laundry", "asisten rumah tangga", "jasa servis"],
    "Fenomena Umum": ["ekonomi", "investasi", "pertumbuhan"],
}


def pola(kata):
    return re.compile(r"\b(" + "|".join(map(re.escape, kata)) + r")", re.I)


def pola_utuh(kata):
    return re.compile(r"\b(" + "|".join(map(re.escape, kata)) + r")\b", re.I)


POLA_TOPIK = {n: pola(k) for n, k in TOPIK.items()}
POLA_SEKTOR = {n: pola_utuh(k) for n, k in SEKTOR.items()}

kunci = threading.Lock()
berita = {}  # id -> berita
prioritas = []  # id berita yang sedang tampil di layar
status = {"sedang": False, "diperbarui": "", "versi": 0, "galat": "", "lengkap": False}
minta_segarkan = threading.Event()


def ambil(url, data=None, batas=1_500_000, timeout=15):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept-Language": "id"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(batas).decode(r.headers.get_content_charset() or "utf-8", "replace")


def sidik(judul):
    return re.sub(r"\W+", "", judul.lower())[:120]


def cari_google(kueri):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": kueri, "hl": "id", "gl": "ID", "ceid": "ID:id"})
    for item in ET.fromstring(ambil(url, batas=5_000_000)).iter("item"):
        sumber = (item.findtext("source") or "").strip()
        judul = (item.findtext("title") or "").strip()
        if sumber and judul.endswith(" - " + sumber):
            judul = judul[: -len(sumber) - 3]
        try:
            waktu = parsedate_to_datetime(item.findtext("pubDate")).astimezone(WITA)
        except (TypeError, ValueError):
            continue
        yield {"judul": judul, "sumber": sumber, "waktu": waktu.isoformat(timespec="minutes"),
               "google": item.findtext("link") or ""}


def cari_bing(kueri):
    """Bing News memberi alamat asli dan foto langsung, tapi hanya sekitar 10 berita per pencarian."""
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode(
        {"q": kueri, "format": "rss", "setlang": "id", "cc": "ID", "qft": 'sortbydate="1"'})
    for item in ET.fromstring(ambil(url, batas=3_000_000)).iter("item"):
        bagian = {e.tag.split("}")[-1]: (e.text or "").strip() for e in item}
        asli = urllib.parse.parse_qs(urllib.parse.urlparse(bagian.get("link", "")).query).get("url", [""])[0]
        if not asli.startswith(("http://", "https://")) or not bagian.get("title"):
            continue
        try:
            waktu = parsedate_to_datetime(bagian["pubDate"]).astimezone(WITA)
        except (KeyError, TypeError, ValueError):
            continue
        foto = bagian.get("Image", "")
        yield {"judul": bagian["title"], "sumber": bagian.get("Source", ""), "waktu": waktu.isoformat(timespec="minutes"),
               "link": asli, "gambar": foto.replace("http://", "https://", 1) + "&w=360&h=240&c=14" if foto else "",
               "ringkasan": " ".join(re.sub(r"<[^>]+>", " ", html.unescape(bagian.get("description", ""))).split())[:320]}


def kumpulkan_bing():
    """Tambahkan berita dari Bing, atau lengkapi berita yang sama dari Google dengan link asli dan foto."""
    kueri = [(n, f"Balikpapan ({' OR '.join(chr(34) + k + chr(34) if ' ' in k else k for k in kata)})")
             for n, kata in list(TOPIK.items()) + list(SEKTOR.items())]

    def satu(q):
        try:
            return q[0], list(cari_bing(q[1]))
        except Exception:
            return q[0], []

    with kunci:
        per_judul = {sidik(b["judul"])[:50]: b for b in berita.values()}
        per_link = {b["link"]: b for b in berita.values() if b["link"]}
    with ThreadPoolExecutor(max_workers=2) as ex:
        hasil = list(ex.map(satu, kueri))
    with kunci:
        for nama, baris in hasil:
            for b in baris:
                if b["waktu"][:10] < MULAI_ARSIP.isoformat():
                    continue
                ada = per_judul.get(sidik(b["judul"])[:50]) or per_link.get(b["link"])
                if ada is None:
                    i = sidik(b["judul"])
                    ada = berita[i] = {"id": i, "judul": b["judul"], "sumber": b["sumber"], "waktu": b["waktu"],
                                       "google": "", "link": "", "ringkasan": "", "coba": 9, "dari": [],
                                       "masuk": dt.datetime.now(WITA).isoformat(timespec="seconds")}
                    per_judul[i[:50]] = ada
                    status["versi"] += 1
                for kolom in ("link", "gambar", "ringkasan"):
                    if b[kolom] and not ada.get(kolom):
                        ada[kolom] = b[kolom]
                        status["versi"] += 1
                if b["link"]:
                    per_link[b["link"]] = ada
                if nama in TOPIK and nama not in ada["dari"]:
                    ada["dari"].append(nama)


def rentang_pencarian():
    """Jendela pencarian satu hari, terbaru dulu.

    Google News hanya memberi 100 hasil per pencarian, jadi jendela sempit mencegah berita terpotong
    dan membuat jumlah berita antarhari bisa dibandingkan.
    """
    hari = dt.datetime.now(WITA).date()
    if status["lengkap"] and status["diperbarui"]:
        mulai = dt.date.fromisoformat(status["diperbarui"][:10]) - dt.timedelta(days=1)
        mulai = max(mulai, hari - dt.timedelta(days=100))
    else:  # pertama kali: sejak MULAI_ARSIP (sehari lebih awal karena jendela Google memakai UTC)
        mulai = MULAI_ARSIP - dt.timedelta(days=1)
    jendela = []
    while mulai <= hari:
        jendela.append(f"after:{mulai} before:{mulai + dt.timedelta(days=1)}")
        mulai += dt.timedelta(days=1)
    return jendela[::-1]


def kumpulkan():
    pertama = not status["lengkap"]
    try:
        kumpulkan_bing()
    except Exception as e:  # Bing hanya pelengkap; gangguan di sini tidak menghentikan Google
        print(f"Bing News gagal: {e}", flush=True)
    kueri = []
    for rentang in rentang_pencarian():
        for nama, kata in list(TOPIK.items()) + list(SEKTOR.items()):
            gabungan = " OR ".join(f'"{k}"' if " " in k else k for k in kata)
            kueri.append((nama, f"Balikpapan ({gabungan}) {rentang}"))

    def satu(q):
        try:
            return q[0], list(cari_google(q[1])), None
        except Exception as e:
            return q[0], [], str(e)

    gagal = 0
    sekarang = lambda: dt.datetime.now(WITA).isoformat(timespec="seconds")
    with ThreadPoolExecutor(max_workers=4) as ex:
        for n, (nama, baris, galat) in enumerate(ex.map(satu, kueri), 1):
            gagal += bool(galat)
            with kunci:
                for b in baris:
                    i = sidik(b["judul"])
                    if i not in berita:
                        berita[i] = {**b, "id": i, "link": "", "ringkasan": "", "coba": 0,
                                     "masuk": sekarang(), "dari": []}
                        status["versi"] += 1
                    if nama in TOPIK and nama not in berita[i]["dari"]:
                        berita[i]["dari"].append(nama)
            if pertama and n == 66:  # dua hari terbaru sudah ada: tampilkan dulu, riwayat menyusul
                status["diperbarui"] = sekarang()
                simpan()
    if gagal == len(kueri):
        status["galat"] = "Tidak bisa menghubungi sumber berita. Periksa koneksi internet."
    else:
        status["galat"] = ""
        status["diperbarui"] = sekarang()
        status["lengkap"] = gagal < len(kueri) * 0.2
    simpan()


def link_asli(link_google):
    """Ubah link Google News menjadi link situs beritanya."""
    u = urllib.parse.urlparse(link_google)
    kode = u.path.rsplit("/", 1)[-1]
    if u.scheme != "https" or u.hostname != "news.google.com" or not re.fullmatch(r"[\w-]+", kode):
        raise ValueError("Link tidak dikenali.")
    hal = ambil(f"https://news.google.com/rss/articles/{kode}")
    tanda = re.search(r'data-n-a-sg="([^"]+)"', hal).group(1)
    waktu = re.search(r'data-n-a-ts="([^"]+)"', hal).group(1)
    isi = json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "ID:id", None, 1, None, None,
                                      None, None, None, 0, 1], "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0,
                                     None, 0], kode, int(waktu), tanda])
    data = urllib.parse.urlencode({"f.req": json.dumps([[["Fbv4je", isi]]])}).encode()
    jawab = ambil("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=data)
    url = json.loads(json.loads(jawab.split("\n\n", 1)[1])[0][2])[1]
    if not url.startswith(("http://", "https://")):
        raise ValueError("Link tidak dikenali.")
    return url


# Google membatasi permintaan pengubah link. Semua permintaan lewat satu pintu, berjarak, dan
# berhenti sementara saat Google menolak (429), supaya alamat IP tidak makin dibatasi.
pintu_google = threading.Lock()
dingin = {"sampai": 0.0, "jeda": 120}


def selesaikan(b):
    """Link situs berita untuk satu berita, atau None bila belum bisa diperoleh sekarang."""
    if b["link"]:
        return b["link"]
    with pintu_google:
        if time.time() < dingin["sampai"]:
            return None
        try:
            url = link_asli(b["google"])
        except urllib.error.HTTPError as e:
            if e.code == 429:
                dingin["sampai"] = time.time() + dingin["jeda"]
                print(f"Google meminta jeda; link dilanjutkan {dingin['jeda'] // 60} menit lagi.", flush=True)
                dingin["jeda"] = min(dingin["jeda"] * 2, 1800)
            return None
        except Exception:
            return None
        dingin["jeda"] = 120
        time.sleep(1.2)
    with kunci:
        b["link"] = url
        status["versi"] += 1
    return url


def isi_halaman(url):
    """Ringkasan dan foto utama yang disediakan situs berita itu sendiri (meta og:)."""
    hal = ambil(url, batas=600_000, timeout=12)
    meta = {}
    for tag in re.findall(r"<meta\b[^>]*>", hal, re.I):
        k = re.search(r"""(?:name|property)\s*=\s*["']([^"']+)["']""", tag, re.I)
        v = re.search(r"""content\s*=\s*(["'])(.*?)\1""", tag, re.I | re.S)
        if k and v and v.group(2).strip():
            meta.setdefault(k.group(1).lower(), html.unescape(v.group(2)).strip())
    teks = " ".join((meta.get("og:description") or meta.get("description") or "").split())[:320]
    gambar = ""
    for kunci_meta in ("og:image", "og:image:secure_url", "twitter:image"):
        if meta.get(kunci_meta):
            gambar = urllib.parse.urljoin(url, meta[kunci_meta])
            break
    return teks, gambar if gambar.startswith(("http://", "https://")) else ""


def lengkapi():
    """Lengkapi link, ringkasan, dan foto di belakang layar, satu per satu.

    Berita yang sedang tampil di layar didahulukan, sisanya mulai dari yang terbaru.
    """
    perlu = lambda b: b["coba"] < 2 or (b["link"] and "gambar" not in b)
    hitung = 0
    while True:
        with kunci:
            antre = [berita[i] for i in prioritas if i in berita and perlu(berita[i])]
            if not antre:
                antre = sorted((b for b in berita.values() if perlu(b)),
                               key=lambda b: b["waktu"], reverse=True)[:1]
        if time.time() < dingin["sampai"]:  # sedang dijeda Google: kerjakan yang linknya sudah ada
            antre = [x for x in antre if x["link"]]
            if not antre:
                time.sleep(min(30, max(1, dingin["sampai"] - time.time())))
                continue
        if not antre:
            time.sleep(5)
            continue
        b = antre[0]
        url = selesaikan(b)
        if not url:
            if time.time() < dingin["sampai"]:
                time.sleep(min(30, max(1, dingin["sampai"] - time.time())))
            else:
                b["coba"] += 1
            continue
        try:
            teks, gambar = isi_halaman(url)
        except Exception:
            teks, gambar = "", ""
        with kunci:
            b.update(ringkasan=teks or b["ringkasan"], gambar=gambar, coba=9)
            status["versi"] += 1
        hitung += 1
        if hitung % 10 == 0:
            simpan()
        time.sleep(1 if b["id"] in prioritas else 3)


def halaman_tertunda(judul, sumber):
    cari = "https://www.google.com/search?q=" + urllib.parse.quote(f'"{judul}" {sumber}')
    return f"""<!DOCTYPE html><html lang="id"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Link belum tersedia</title><body style="font:16px/1.6 'Segoe UI',sans-serif;background:#f3f5f8;color:#14202e;display:grid;place-items:center;min-height:100vh;margin:0">
<main style="background:#fff;border:1px solid #e3e8ef;border-radius:14px;padding:28px;max-width:460px;margin:16px">
<h1 style="font-size:20px;margin:0 0 8px;color:#0b1f3a">Link berita belum bisa dibuka langsung</h1>
<p style="margin:0 0 18px;color:#5b6878">Google sedang membatasi permintaan, jadi alamat asli beritanya belum diperoleh. Coba lagi beberapa menit lagi, atau cari judulnya langsung.</p>
<a href="{html.escape(cari)}" style="display:inline-block;background:#1f6feb;color:#fff;text-decoration:none;border-radius:9px;padding:9px 16px;font-weight:600;margin-right:8px">Cari judul di Google</a>
<a href="javascript:location.reload()" style="color:#1f6feb;font-weight:600">Coba lagi</a></main></body></html>""".encode()


def putaran():
    while True:
        status["sedang"] = True
        try:
            kumpulkan()
        except Exception as e:
            status["galat"] = f"Pembaruan gagal: {e}"
        status["sedang"] = False
        minta_segarkan.wait(SELANG_MENIT * 60)
        minta_segarkan.clear()


def simpan():
    with kunci:
        isi = json.dumps({"diperbarui": status["diperbarui"], "lengkap": status["lengkap"], "mulai": MULAI_ARSIP.isoformat(),
                          "berita": list(berita.values())},
                         ensure_ascii=False)
        sementara = ARSIP.with_suffix(".tmp")
        sementara.write_text(isi, encoding="utf-8")
        os.replace(sementara, ARSIP)


def muat():
    try:
        isi = json.loads(ARSIP.read_text(encoding="utf-8"))
        berita.update({b["id"]: b for b in isi["berita"]})
        status["diperbarui"] = isi["diperbarui"]
        status["lengkap"] = isi.get("lengkap", False) and isi.get("mulai") == MULAI_ARSIP.isoformat()
    except (OSError, ValueError, KeyError):
        pass


def daftar():
    with kunci:
        semua = [dict(b) for b in berita.values()]
    hasil = []
    for b in semua:
        if b["waktu"][:10] < MULAI_ARSIP.isoformat():
            continue
        halaman = urllib.parse.urlparse(b["link"]).path.replace("-", " ")
        if not TEMPAT.search(f'{b["judul"]} {b["ringkasan"]} {halaman}'):
            continue
        teks = f'{b["judul"]} {b["ringkasan"]}'
        hasil.append({
            "id": b["id"], "judul": b["judul"], "sumber": b["sumber"], "waktu": b["waktu"],
            "masuk": b["masuk"], "ringkasan": b["ringkasan"], "link": b["link"], "gambar": b.get("gambar", ""),
            "topik": [n for n, p in POLA_TOPIK.items() if n in b["dari"] or p.search(teks)],
            "sektor": [n for n, p in POLA_SEKTOR.items() if p.search(teks)],
        })
    hasil.sort(key=lambda b: b["waktu"], reverse=True)
    return {"berita": hasil, "topik": list(TOPIK), "sektor": list(SEKTOR), "mulai": MULAI_ARSIP.isoformat(), **status}


def alamat_jaringan():
    """Alamat komputer ini di jaringan kantor."""
    try:
        semua = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []
    return [a for a in semua if re.match(r"(192\.168|10|172\.(1[6-9]|2\d|3[01]))\.", a)]


# Nama yang boleh dipakai untuk membuka aplikasi; diisi lagi saat mode tim.
alamat_sah = {"127.0.0.1", "localhost"}


class Pelayan(BaseHTTPRequestHandler):
    def kirim(self, kode, isi, jenis="application/json"):
        data = isi if isinstance(isi, bytes) else json.dumps(isi).encode()
        self.send_response(kode)
        self.send_header("Content-Type", jenis + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def lokal(self):
        nama, _, port = (self.headers.get("Host") or "").lower().rpartition(":")
        if AWAN:
            return True
        return port == str(PORT) and nama in alamat_sah

    def do_GET(self):
        if not self.lokal():
            return self.kirim(403, {"galat": "ditolak"})
        if self.path == "/":
            return self.kirim(200, (FOLDER / "tampilan.html").read_bytes(), "text/html")
        if self.path.startswith("/buka?"):
            id_ = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id") or [""])[0]
            b = berita.get(id_)
            if not b:
                return self.kirim(404, {"galat": "tidak ada"})
            url = selesaikan(b)
            if url:
                self.send_response(302)
                self.send_header("Location", url)
                self.end_headers()
                return
            return self.kirim(200, halaman_tertunda(b["judul"], b["sumber"]), "text/html")
        if self.path == "/api/berita":
            return self.kirim(200, daftar())
        if self.path == "/api/status":
            return self.kirim(200, status)
        self.kirim(404, {"galat": "tidak ada"})

    def do_POST(self):
        # Content-Type JSON mencegah situs lain memicu aksi diam-diam.
        if (self.path not in ("/api/segarkan", "/api/tampil", "/api/tautan") or not self.lokal()
                or self.headers.get("Content-Type") != "application/json"):
            return self.kirim(403, {"galat": "ditolak"})
        panjang = max(0, min(int(self.headers.get("Content-Length", 0)), 20_000))
        try:
            isi = json.loads(self.rfile.read(panjang) or b"{}")
            if self.path == "/api/segarkan":
                # Banyak pengguna: jangan mencari ulang bila baru saja diperbarui.
                batas = (dt.datetime.now(WITA) - dt.timedelta(minutes=5)).isoformat(timespec="seconds")
                if status["diperbarui"] < batas:
                    minta_segarkan.set()
            elif self.path == "/api/tampil":
                baru = [str(i) for i in isi["id"]][:50]
                prioritas[:] = list(dict.fromkeys(baru + prioritas))[:150]
            else:
                b = berita.get(str(isi["id"]))
                return self.kirim(200, {"link": (selesaikan(b) or "") if b else ""})
        except (ValueError, KeyError, TypeError):
            return self.kirim(400, {"galat": "tidak valid"})
        self.kirim(200, {})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    tim = "--tim" in sys.argv
    alamat = f"http://127.0.0.1:{PORT}"
    try:
        if AWAN:
            raise OSError
        socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
        print("Aplikasi sudah berjalan di komputer ini.")
        if tim:
            input("Tutup dulu jendela hitam yang lama, lalu jalankan lagi. Tekan Enter...")
        else:
            webbrowser.open(alamat)
        sys.exit()
    except OSError:
        pass
    ThreadingHTTPServer.allow_reuse_address = False
    server = ThreadingHTTPServer(("0.0.0.0" if tim or AWAN else "127.0.0.1", PORT), Pelayan)
    muat()
    threading.Thread(target=putaran, daemon=True).start()
    threading.Thread(target=lengkapi, daemon=True).start()
    print(f"Aplikasi berjalan. Di komputer ini: {alamat}")
    if tim:
        nama = socket.gethostname()
        ip = alamat_jaringan()
        alamat_sah.update([nama.lower(), *ip])
        print("\nBagikan salah satu alamat ini ke anggota tim (jaringan kantor yang sama):")
        for a in [nama, *ip]:
            print(f"    http://{a}:{PORT}")
        print("\nBila Windows bertanya soal firewall, izinkan untuk jaringan Private.")
    print(f"Berita diperbarui tiap {SELANG_MENIT} menit. Tutup jendela ini untuk berhenti.", flush=True)
    if "--tanpa-browser" not in sys.argv and not AWAN:
        threading.Timer(0.8, webbrowser.open, [alamat]).start()
    server.serve_forever()
