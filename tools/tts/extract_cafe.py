#!/usr/bin/env python3
"""カフェの会話文を抜き出して voices.json に登録する。

表示される文字列そのものをキーにしたいので、C のソースに書かれている
リテラルをコンパイラと同じようにバイト列へ復元し、その FNV-1a ハッシュを
持たせる。こうすると会話データ側には一切手を入れずに済み、再生側は
text_printer_set_string に渡された文字列をハッシュして引くだけでよい。

    python3 tools/tts/extract_cafe.py [--write]
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
PATH_VOICES = os.path.join(HERE, "voices.json")
PATH_DIALOGUE = os.path.join(REPO, "data", "scenes", "cafe", "dialogue.c")
PATH_CAFE = os.path.join(REPO, "src", "scenes", "cafe.c")

# 会話文は Shift-JIS で書かれている
ENCODING = "cp932"


def decode_c_string(raw):
    """C のリテラル本体（引用符の中身）をバイト列に直す。

    \\n などの標準的なエスケープと、色替えに使われている 8 進エスケープ
    （"\\0051" は \\005 のあと文字の '1'）を解決する。
    """
    out = bytearray()
    i = 0
    simple = {"n": 0x0A, "t": 0x09, "r": 0x0D, "0": 0x00,
              "\\": 0x5C, '"': 0x22, "'": 0x27}
    while i < len(raw):
        c = raw[i]
        if c != "\\":
            out += c.encode(ENCODING)
            i += 1
            continue
        i += 1
        if i >= len(raw):
            break
        c = raw[i]
        if c in "01234567":
            # 8 進エスケープは最大 3 桁
            digits = ""
            while i < len(raw) and raw[i] in "01234567" and len(digits) < 3:
                digits += raw[i]
                i += 1
            out.append(int(digits, 8) & 0xFF)
        elif c in simple:
            out.append(simple[c])
            i += 1
        else:
            out += c.encode(ENCODING)
            i += 1
    return bytes(out)


def fnv1a(data):
    h = 0x811C9DC5
    for b in data:
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h


def join_literals(chunk):
    """連続する "..." を C と同じように連結して、生の中身を返す。"""
    return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', chunk))


def readable(raw):
    """読み上げ用に、装飾コードを落として1行にする。

    色替えなどは「制御コード + パラメータ1文字」で書かれているので
    （"\\0051" なら \\005 とその引数 '1'）、両方まとめて落とす。
    """
    s = re.sub(r"\\0\d\d.", "", raw)
    s = re.sub(r"\\[nrt]", " ", s)
    s = s.replace("\\", "")
    return re.sub(r"\s+", " ", s).strip()


def extract_dialogue_arrays():
    """dialogue.c の各配列の要素を取り出す。"""
    text = open(PATH_DIALOGUE, "rb").read().decode(ENCODING, errors="replace")
    found = []
    for m in re.finditer(r"const char \*(\w+)\[\]\s*=\s*\{(.*?)\n\};", text, re.DOTALL):
        name, body = m.group(1), m.group(2)
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.DOTALL)   # 区切りコメント
        for idx, chunk in enumerate(re.split(r",\s*\n", body)):
            raw = join_literals(chunk)
            if not raw.strip():
                continue
            found.append((f"{name}[{idx}]", raw))
    return found


def extract_inline_strings():
    """cafe.c に直接書かれている string = "..." を取り出す。"""
    text = open(PATH_CAFE, "rb").read().decode(ENCODING, errors="replace")
    found = []
    for m in re.finditer(r"string = ((?:\s*\"(?:[^\"\\]|\\.)*\")+)\s*;", text):
        raw = join_literals(m.group(1))
        if raw.strip():
            found.append(("cafe.c inline", raw))
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--write", action="store_true", help="voices.json に書き込む")
    args = ap.parse_args()

    items = extract_dialogue_arrays() + extract_inline_strings()

    seen = {}
    entries = []
    for where, raw in items:
        data = decode_c_string(raw)
        h = fnv1a(data)
        text = readable(raw)
        if not text:
            continue
        if h in seen:
            continue   # 同じ文言は 1 つの音声で足りる
        seen[h] = where
        entries.append({"hash": h, "reading": text, "where": where})

    print(f"抜き出した会話: {len(entries)} 件（重複除去後）")
    print(f"総文字数: {sum(len(e['reading']) for e in entries)}")

    if not args.write:
        for e in entries[:5]:
            print(f"  {e['hash']:08x} {e['reading'][:50]}")
        print("...(--write で voices.json に登録)")
        return

    cfg = json.load(open(PATH_VOICES, encoding="utf-8"))
    have = {p["id"] for p in cfg["phrases"]}
    added = 0
    for i, e in enumerate(entries):
        vid = f"v_cafe_{i:03d}"
        if vid in have:
            continue
        cfg["phrases"].append({
            "id": vid,
            "kind": "cafe",
            "hash": e["hash"],
            "display": e["reading"],
            "reading": e["reading"],
        })
        added += 1
    json.dump(cfg, open(PATH_VOICES, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"voices.json に {added} 件追加")


if __name__ == "__main__":
    main()
