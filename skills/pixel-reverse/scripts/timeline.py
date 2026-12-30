"""Write and read Final Cut Pro 7 XML (xmeml 5), the format Premiere Pro and Resolve both import."""
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote, unquote, urlparse


def _sub(parent, tag, text=None, **attrs):
    e = ET.SubElement(parent, tag, attrs)
    if text is not None:
        e.text = str(text)
    return e


def _rate(parent, fps):
    r = _sub(parent, "rate")
    _sub(r, "timebase", round(fps))
    _sub(r, "ntsc", "TRUE" if fps.denominator == 1001 else "FALSE")


def to_url(path):
    return "file://localhost/" + quote(Path(path).resolve().as_posix().lstrip("/"), safe="/")


def from_url(url):
    p = unquote(urlparse(url).path)
    return Path(p[1:] if len(p) > 2 and p[2] == ":" else p)


class Timeline:
    def __init__(self, name, info):
        self.info, self.fps, self.files = info, info["fps"], {}
        self.n = 0
        self.root = ET.Element("xmeml", version="5")
        s = self.seq = _sub(self.root, "sequence", id="sequence-1")
        _sub(s, "name", name)
        _sub(s, "duration", info["frames"])
        _rate(s, self.fps)
        tc = _sub(s, "timecode")
        _rate(tc, self.fps)
        _sub(tc, "string", "00:00:00:00")
        _sub(tc, "frame", 0)
        _sub(tc, "displayformat", "NDF")
        media = _sub(s, "media")
        self.video = _sub(media, "video")
        self._format(self.video)
        self.audio = _sub(media, "audio")

    def _format(self, parent):
        sc = _sub(_sub(parent, "format"), "samplecharacteristics")
        self._video_sc(sc)

    def _video_sc(self, sc):
        _rate(sc, self.fps)
        _sub(sc, "width", self.info["width"])
        _sub(sc, "height", self.info["height"])
        _sub(sc, "anamorphic", "FALSE")
        _sub(sc, "pixelaspectratio", "square")
        _sub(sc, "fielddominance", "none")

    def _file(self, item, path, frames, audio):
        key = str(path)
        if key in self.files:
            _sub(item, "file", id=self.files[key])
            return
        fid = self.files[key] = f"file-{len(self.files) + 1}"
        f = _sub(item, "file", id=fid)
        _sub(f, "name", Path(path).name)
        _sub(f, "pathurl", to_url(path))
        _rate(f, self.fps)
        _sub(f, "duration", frames)
        m = _sub(f, "media")
        self._video_sc(_sub(_sub(m, "video"), "samplecharacteristics"))
        if audio:
            a = _sub(m, "audio")
            sc = _sub(a, "samplecharacteristics")
            _sub(sc, "depth", 16)
            _sub(sc, "samplerate", audio["rate"])
            _sub(a, "channelcount", audio["channels"])

    def track(self, kind="video"):
        return _sub(getattr(self, kind), "track")

    def _item(self, track, tag, name, start, end, src_in, duration):
        self.n += 1
        c = _sub(track, tag, id=f"{tag}-{self.n}")
        _sub(c, "name", name)
        _sub(c, "enabled", "TRUE")
        _sub(c, "duration", duration)
        _rate(c, self.fps)
        for k, v in (("start", start), ("end", end), ("in", src_in), ("out", src_in + end - start)):
            _sub(c, k, v)
        return c

    def clip(self, track, name, path, start, end, src_in=0, file_frames=None, alpha=False,
             audio=None, audio_channel=None):
        frames = file_frames or end - start
        c = self._item(track, "clipitem", name, start, end, src_in, frames)
        if alpha:
            _sub(c, "alphatype", "straight")
        self._file(c, path, frames, audio)
        if audio_channel:
            st = _sub(c, "sourcetrack")
            _sub(st, "mediatype", "audio")
            _sub(st, "trackindex", audio_channel)

    def text(self, track, text, start, end, size, rgb, centre):
        """A live text generator: real, retypeable text."""
        g = self._item(track, "generatoritem", text, start, end, 0, end - start)
        e = _sub(g, "effect")
        for k, v in (("name", "Text"), ("effectid", "Text"), ("effectcategory", "Text"),
                     ("effecttype", "generator"), ("mediatype", "video")):
            _sub(e, k, v)

        def param(pid, name, value):
            p = _sub(e, "parameter")
            _sub(p, "parameterid", pid)
            _sub(p, "name", name)
            v = _sub(p, "value", None if isinstance(value, dict) else value)
            if isinstance(value, dict):
                for k, x in value.items():
                    _sub(v, k, x)

        param("str", "Text", text)
        param("fontname", "Font", "Arial")
        param("fontsize", "Size", size)
        param("fontstyle", "Style", 2)
        param("fontalign", "Alignment", 2)
        param("fontcolor", "Font Color", dict(alpha=255, red=rgb[0], green=rgb[1], blue=rgb[2]))
        param("origin", "Origin", dict(horiz=round(centre[0] / self.info["width"] - .5, 5),
                                       vert=round(centre[1] / self.info["height"] - .5, 5)))

    def write(self, path):
        ET.indent(self.root)
        body = ET.tostring(self.root, encoding="unicode")
        Path(path).write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + body + "\n",
                              encoding="utf-8")


def read(path):
    """Return the facts an editor would take from the file."""
    seq = ET.parse(path).getroot().find("sequence")
    here = Path(path).resolve().parent

    def locate(url):
        """Editors need absolute paths. If the project was moved or cloned, look in its own media folder."""
        p = from_url(url)
        local = here / "media" / p.name
        return local if local.is_file() else p

    files = {f.get("id"): locate(f.findtext("pathurl")) for f in seq.iter("file") if f.find("pathurl") is not None}

    def tracks(kind):
        out = []
        for t in seq.findall(f"media/{kind}/track"):
            out.append([{
                "name": c.findtext("name"), "enabled": c.findtext("enabled") != "FALSE",
                "file": files[c.find("file").get("id")],
                **{k: int(c.findtext(k)) for k in ("start", "end", "in", "out")},
            } for c in t.findall("clipitem")])
        return out

    base, ntsc = int(seq.findtext("rate/timebase")), seq.findtext("rate/ntsc") == "TRUE"
    sc = "media/video/format/samplecharacteristics/"
    return {"fps": Fraction(base * 1000, 1001) if ntsc else Fraction(base),
            "frames": int(seq.findtext("duration")),
            "width": int(seq.findtext(sc + "width")), "height": int(seq.findtext(sc + "height")),
            "video": tracks("video"), "audio": tracks("audio")}
