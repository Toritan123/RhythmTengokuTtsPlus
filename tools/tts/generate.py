#!/usr/bin/env python3
"""talkmodachi API でTTSボイスを一括生成する。

使い方:
    python3 tools/tts/generate.py             # 未生成のものだけ
    python3 tools/tts/generate.py --force     # 全部再生成
    python3 tools/tts/generate.py v_remix_1   # IDを指定して個別生成

設定は tools/tts/voices.json を編集。
"""
import argparse
import json
import os
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
CONFIG_PATH = os.path.join(HERE, "voices.json")


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


# 生成済み wav の素性を控えておき、reading やパラメータを変えたときに
# --force を付け忘れても作り直されるようにする。
MANIFEST_PATH = os.path.join(HERE, "generated.json")


def load_manifest():
    if not os.path.exists(MANIFEST_PATH):
        return {}
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_manifest(manifest):
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def manifest_key(params):
    """wav の内容を決めるものだけを並べた指紋。"""
    return json.dumps({k: params[k] for k in sorted(params)}, ensure_ascii=False)


def build_params(defaults, phrase):
    params = dict(defaults)
    params.update(phrase.get("overrides", {}))
    params["text"] = phrase["reading"]
    return params


USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Safari/605.1.15"


def http_post(url, data, referer=None, retries=3, timeout=60):
    body = urllib.parse.urlencode(data).encode("utf-8")
    headers = {
        "User-Agent": USER_AGENT,
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    last = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:
            last = e
            print(f"  retry in {2*(attempt+1)}s ({e})", file=sys.stderr)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"POST failed: {last}")


def http_get(url, retries=3, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:
            last = e
            print(f"  retry in {2*(attempt+1)}s ({e})", file=sys.stderr)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET failed: {last}")


SAMPLE_RATE = 8000  # GBA ROM 節約用の低レート。voice には十分

# BGM に埋もれないよう、各クリップをピーク正規化して最大音量にする。
# 8bit PCM 変換でダイナミックレンジが狭いので、フルスケール近くまで持ち上げる。
PEAK_TARGET = 0.97   # フルスケールに対する目標ピーク（クリップ防止に少し余裕）

# ReadSpeaker デモは「これはデモ音声です」(約0.72s) を挿入するが、その位置は
# text によって「本編の前」だったり「本編の後」だったりする（固定ではない）。
# → 純粋な透かし波形をリファレンスとして持ち、相互相関で位置を特定して除去する。
SILENCE_RMS = 250        # これ未満を無音とみなす（s16 振幅）
SILENCE_WIN_SEC = 0.02   # 無音判定窓
_WATERMARK_CACHE = None   # numpy 配列（8kHz mono float32）


def _pcm_from_mp3(mp3_bytes, gain_db=None):
    """mp3 → 8kHz mono s16 numpy 配列。"""
    import numpy as np
    args = ["ffmpeg", "-y", "-loglevel", "error", "-i", "pipe:0"]
    if gain_db is not None:
        args += ["-af", f"volume={gain_db}dB"]
    args += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"]
    proc = subprocess.run(args, input=mp3_bytes, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode(errors='replace')}")
    return np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32)


def _get_watermark():
    """デモ透かし「これはデモ音声です」の純粋波形（無音を句点で取得）を返す。"""
    global _WATERMARK_CACHE
    if _WATERMARK_CACHE is not None:
        return _WATERMARK_CACHE
    import numpy as np
    # 「。」だけ送ると透かし + 末尾無音のみが返る
    data = {
        "action": "submit", "lang": "日本語", "voice": "Hikari (女性)",
        "text": "。", "speed": 120, "volume": 100, "pitch": 135, "format": "mp3",
    }
    resp = http_post("https://readspeaker.jp/voicedemo/vd_ajax.php", data,
                     referer="https://readspeaker.jp/voicedemo/index.html")
    raw = json.loads(resp.decode("utf-8"))
    if isinstance(raw, str):
        raw = json.loads(raw)
    mp3 = http_get(raw["links"]["mp3"])
    pcm = _pcm_from_mp3(mp3)
    # 有声部分だけを切り出す（前後無音を除去）
    win = int(SAMPLE_RATE * SILENCE_WIN_SEC)
    rms = np.sqrt(np.convolve(pcm.astype(np.float64) ** 2,
                              np.ones(win) / win, mode="same"))
    voiced = np.where(rms >= SILENCE_RMS)[0]
    if len(voiced) == 0:
        raise RuntimeError("watermark reference has no voiced audio")
    wm = pcm[voiced[0]:voiced[-1] + 1]
    _WATERMARK_CACHE = wm
    return wm


def _remove_watermark(pcm, wm):
    """相互相関で透かし位置を特定し、透かし + 周辺無音を除去して返す。"""
    import numpy as np
    if len(pcm) <= len(wm):
        return pcm
    # 正規化相互相関で最良一致位置を探す
    a = pcm - pcm.mean()
    b = wm - wm.mean()
    corr = np.correlate(a, b, mode="valid")
    # 各位置のエネルギーで正規化
    energy = np.sqrt(np.convolve(pcm.astype(np.float64) ** 2,
                                 np.ones(len(wm)), mode="valid"))
    energy[energy == 0] = 1.0
    score = corr / energy
    pos = int(np.argmax(score))
    wm_start = pos
    wm_end = pos + len(wm)

    # 透かしの前後にある無音まで一緒に削る（境界の残響対策）
    win = int(SAMPLE_RATE * SILENCE_WIN_SEC)
    rms = np.sqrt(np.convolve(pcm.astype(np.float64) ** 2,
                              np.ones(win) / win, mode="same"))
    # 前方向：無音の間だけ削り広げる
    while wm_start > 0 and rms[wm_start - 1] < SILENCE_RMS:
        wm_start -= 1
    # 後方向：無音の間だけ削り広げる
    while wm_end < len(pcm) and rms[min(wm_end, len(pcm) - 1)] < SILENCE_RMS:
        wm_end += 1

    kept = np.concatenate([pcm[:wm_start], pcm[wm_end:]])
    return _collapse_silence(kept)


# 内部の長い無音は短いポーズに詰める（本編内の文間ポーズは残す）。
MAX_INTERNAL_SILENCE_SEC = 0.18  # これを超える無音はこの長さに詰める
EDGE_PAD_SEC = 0.03              # 先頭・末尾に残す余白


def _collapse_silence(pcm):
    """先頭/末尾の無音を除去し、内部の長すぎる無音を詰める。"""
    import numpy as np
    win = int(SAMPLE_RATE * SILENCE_WIN_SEC)
    rms = np.sqrt(np.convolve(pcm.astype(np.float64) ** 2,
                              np.ones(win) / win, mode="same"))
    voiced = rms >= SILENCE_RMS
    idx = np.where(voiced)[0]
    if len(idx) == 0:
        return pcm
    pad = int(SAMPLE_RATE * EDGE_PAD_SEC)
    maxsil = int(SAMPLE_RATE * MAX_INTERNAL_SILENCE_SEC)

    # 先頭・末尾トリム
    start = max(0, idx[0] - pad)
    end = min(len(pcm), idx[-1] + 1 + pad)
    core = pcm[start:end]
    v = voiced[start:end]

    # 内部無音ランを詰める（保持するサンプルのマスクを作ってから一括抽出）
    keep_mask = np.ones(len(core), dtype=bool)
    i = 0
    n = len(core)
    while i < n:
        if v[i]:
            i += 1
            continue
        j = i
        while j < n and not v[j]:
            j += 1
        run = j - i
        if run > maxsil:
            # 無音ランのうち maxsil を超える分を捨てる
            keep_mask[i + maxsil:j] = False
        i = j
    return core[keep_mask]


def mp3_to_wav(mp3_bytes, out_wav_path):
    """mp3 → 8kHz mono s16 wav。デモ透かし除去 + ピーク正規化で最大音量に。"""
    import numpy as np
    pcm = _pcm_from_mp3(mp3_bytes)  # 増幅は後段のピーク正規化で行う
    wm = _get_watermark()
    out = _remove_watermark(pcm, wm)
    # ピーク正規化：フルスケール近くまで持ち上げて BGM に埋もれないようにする
    peak = np.max(np.abs(out)) if len(out) else 0.0
    if peak > 1.0:
        out = out * (PEAK_TARGET * 32767.0 / peak)
    out = np.clip(out, -32768, 32767).astype("<i2")
    with wave.open(out_wav_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(out.tobytes())


def fetch_readspeaker(endpoint, params, out_wav_path):
    """POST → JSON({\"links\":{\"mp3\":URL}}) → GET mp3 → convert to wav."""
    data = {
        "action": "submit",
        "lang": params["lang"],
        "voice": params["voice"],
        "text": params["text"],
        "speed": params["speed"],
        "volume": params["volume"],
        "pitch": params["pitch"],
        "format": params.get("format", "mp3"),
    }
    resp = http_post(endpoint, data, referer="https://readspeaker.jp/voicedemo/index.html")
    # response is a JSON-encoded string containing another JSON string
    raw = json.loads(resp.decode("utf-8"))
    if isinstance(raw, str):
        raw = json.loads(raw)
    mp3_url = raw.get("links", {}).get("mp3")
    if not mp3_url:
        raise RuntimeError(f"no mp3 link in response: {raw}")
    mp3_bytes = http_get(mp3_url)
    if len(mp3_bytes) < 200:
        raise RuntimeError(f"mp3 too short ({len(mp3_bytes)} bytes)")
    mp3_to_wav(mp3_bytes, out_wav_path)


TALKMODACHI_UA = USER_AGENT


def fetch_talkmodachi(endpoint, params, out_wav_path):
    """talkmodachi 用の従来ロジック（GETでwav取得）。"""
    query = urllib.parse.urlencode({
        "text": params["text"],
        "lang": params["lang"],
        "pitch": params["pitch"],
        "speed": params["speed"],
        "quality": params.get("quality", 50),
        "tone": params.get("tone", 50),
        "accent": params.get("accent", 50),
        "intonation": params.get("intonation", 1),
    })
    url = f"{endpoint}?{query}"
    req = urllib.request.Request(url, headers={
        "User-Agent": TALKMODACHI_UA,
        "Accept": "audio/wav, */*",
        "Referer": "https://talkmodachi.dylanpdx.io/",
    })
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    if len(data) < 200:
        raise RuntimeError(f"wav too short ({len(data)} bytes)")
    with open(out_wav_path, "wb") as f:
        f.write(data)




def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*", help="生成したいフレーズID（省略時は全件）")
    parser.add_argument("--force", action="store_true", help="既存ファイルも上書きする")
    parser.add_argument("--dry-run", action="store_true", help="生成内容を出すだけ")
    args = parser.parse_args()

    cfg = load_config()
    out_dir = os.path.join(REPO, cfg["output_dir"])
    os.makedirs(out_dir, exist_ok=True)
    engine = cfg.get("engine", "talkmodachi")

    targets = cfg["phrases"]
    if args.ids:
        wanted = set(args.ids)
        targets = [p for p in targets if p["id"] in wanted]
        missing = wanted - {p["id"] for p in targets}
        if missing:
            print(f"unknown ids: {sorted(missing)}", file=sys.stderr)
            sys.exit(1)

    manifest = load_manifest()
    skipped = generated = failed = 0
    for phrase in targets:
        # `reuse` は別サンプルを共有、`parts` は他フレーズの連結で鳴らすので
        # どちらも独自の wav は持たない
        if phrase.get("reuse") or phrase.get("parts"):
            continue
        out_path = os.path.join(out_dir, phrase["id"] + ".wav")
        rel_path = os.path.relpath(out_path, REPO)
        params = build_params(cfg["defaults"], phrase)

        key = manifest_key(params)
        if os.path.exists(out_path) and not args.force and manifest.get(phrase["id"]) == key:
            print(f"[skip]    {rel_path}  ({phrase['display']})")
            skipped += 1
            continue

        print(f"[gen]     {rel_path}  ({phrase['display']} → {params['text']})")
        if args.dry_run:
            continue

        try:
            if engine == "readspeaker":
                fetch_readspeaker(cfg["endpoint"], params, out_path)
            else:
                fetch_talkmodachi(cfg["endpoint"], params, out_path)
        except Exception as e:
            print(f"[FAIL]    {rel_path}: {e}", file=sys.stderr)
            failed += 1
            continue

        size = os.path.getsize(out_path)
        print(f"          {size} bytes")
        manifest[phrase["id"]] = key
        save_manifest(manifest)
        generated += 1
        time.sleep(0.5)

    print(f"\ndone. generated={generated} skipped={skipped} failed={failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
