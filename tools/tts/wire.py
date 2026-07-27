#!/usr/bin/env python3
"""voices.json のフレーズをオーディオエンジン全体に配線する。

generate.py で wav を生成済みであることを前提。
既に配線済み（s_<id>_seqData が存在）のフレーズはスキップ。

kind フィールドでバンクを振り分ける:
  kind なし (=ゲーム名)  → inst_bank_tts
  kind=desc              → inst_bank_tts_desc
  kind=try_again         → inst_bank_tts_try_again
  kind=ok                → inst_bank_tts_ok
  kind=superb            → inst_bank_tts_superb

lookup テーブル (data/scenes/game_select/tts_voices.inc.c) も自動生成。
"""
import argparse
import json
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))

PATH_VOICES = os.path.join(HERE, "voices.json")
PATH_SAMPLES = os.path.join(REPO, "audio", "samples")
PATH_SEQUENCES = os.path.join(REPO, "audio", "sequences")
PATH_SAMPLE_TABLE = os.path.join(REPO, "audio", "sample_table.json")
PATH_INST_BANKS = os.path.join(REPO, "audio", "instrument_banks.inc.c")
PATH_HEADERS = os.path.join(REPO, "audio", "song_headers.inc.c")
PATH_DEFINES = os.path.join(REPO, "audio", "song_defines.inc.c")
PATH_TITLES = os.path.join(REPO, "audio", "song_titles.inc.c")
PATH_SEQ_DATA = os.path.join(REPO, "include", "sequence_data.h")
PATH_TTS_TABLE = os.path.join(REPO, "data", "scenes", "game_select", "tts_voices.inc.c")
PATH_CAFE_TABLE = os.path.join(REPO, "data", "scenes", "cafe", "tts_voices.inc.c")
# Index-based menu tables: kind -> (output file, C array name).
# Scenes get their own file so each includes only its own tables; several kinds
# may share a file (they're emitted as separate arrays).
MENU_TABLES = {
    "menu_main":    (os.path.join(REPO, "data", "scenes", "main_menu", "tts_voices.inc.c"),
                     "tts_main_menu_table"),
    "menu_options": (os.path.join(REPO, "data", "scenes", "options", "tts_voices.inc.c"),
                     "tts_options_table"),
    "menu_toys":    (os.path.join(REPO, "data", "scenes", "medal_corner", "tts_voices.inc.c"),
                     "tts_toys_table"),
    "menu_endless": (os.path.join(REPO, "data", "scenes", "medal_corner", "tts_voices.inc.c"),
                     "tts_endless_table"),
    "menu_lessons": (os.path.join(REPO, "data", "scenes", "medal_corner", "tts_voices.inc.c"),
                     "tts_lessons_table"),
    "menu_medal":   (os.path.join(REPO, "data", "scenes", "medal_corner", "tts_voices.inc.c"),
                     "tts_medal_misc_table"),
}

PCM_ID_BASE = 5000

DESC_GAP_FRAMES = 60  # 名前を読み終えてから説明文が始まるまでの間 (1秒)

# Emitted at the top of every generated table file. Scenes include exactly one
# such file, so the structs are declared once per translation unit.
TTS_STRUCT_DECL = """#ifndef TTS_PHRASE_DEFINED
#define TTS_PHRASE_DEFINED
struct TtsClip {
    struct SongHeader *song;
    s16 frames;  // how long this clip runs, so the next one starts as it ends
};

struct TtsPhrase {
    const struct TtsClip *clips;
    u8 count;
};
#endif"""

# kind -> (bank_array_name, bank_enum_const, instrument_file_path)
BANK_CONFIG = {
    None:         ("inst_bank_tts",           "INST_BANK_TTS",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts.inc.c")),
    "desc":       ("inst_bank_tts_desc",      "INST_BANK_TTS_DESC",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_desc.inc.c")),
    "try_again":  ("inst_bank_tts_try_again", "INST_BANK_TTS_TRY_AGAIN",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_try_again.inc.c")),
    "ok":         ("inst_bank_tts_ok",        "INST_BANK_TTS_OK",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_ok.inc.c")),
    "superb":     ("inst_bank_tts_superb",    "INST_BANK_TTS_SUPERB",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_superb.inc.c")),
    # All menu voices share one bank (128 slots is plenty for menu text).
    "menu_main":  ("inst_bank_tts_menu",      "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    "menu_options": ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    "menu_toys":    ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    "menu_endless": ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    "menu_lessons": ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    "menu_medal":   ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    # Reusable fragments (numbers, common words) shared by composed phrases.
    "part":         ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
    "cafe_part":    ("inst_bank_tts_menu",    "INST_BANK_TTS_MENU",
                   os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_menu.inc.c")),
}

# 1 バンクは 128 スロットまで（MIDI のプログラム番号が 7bit のため）。
# 溢れる kind は複数バンクを順に使う。
BANK_SLOT_LIMIT = 128

BANK_CHAIN = {
    "cafe": [
        ("inst_bank_tts_cafe",  "INST_BANK_TTS_CAFE",
         os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_cafe.inc.c")),
        ("inst_bank_tts_cafe2", "INST_BANK_TTS_CAFE2",
         os.path.join(REPO, "audio", "instruments", "instruments_bank_tts_cafe.inc.c")),
    ],
}


def bank_for(kind):
    """この kind に使うバンクのうち、まだ空きがある最初のものを返す。"""
    chain = BANK_CHAIN.get(kind)
    if chain is None:
        return BANK_CONFIG[kind]
    banks = read(PATH_INST_BANKS)
    for entry in chain:
        _, _, entries = parse_bank_slots(banks, entry[0])
        if len([e for e in entries if e != "NULL"]) < BANK_SLOT_LIMIT:
            return entry
    raise RuntimeError(f"no room left in banks for kind={kind}")


# kind -> SFX player. 説明文(desc)はゲーム名と同じシーンで共存するため別プレイヤー。
# 結果セリフ(try_again/ok/superb)は別シーンなので名前と衝突しない → PLAYER_4 で可。
PLAYER_BY_KIND = {
    None:        "SFX_PLAYER_4",
    "desc":      "SFX_PLAYER_6",
    "try_again": "SFX_PLAYER_4",
    "ok":        "SFX_PLAYER_4",
    "superb":    "SFX_PLAYER_4",
    "menu_main": "SFX_PLAYER_4",
    "menu_options": "SFX_PLAYER_4",
    "menu_toys": "SFX_PLAYER_4",
    "menu_endless": "SFX_PLAYER_4",
    "menu_lessons": "SFX_PLAYER_4",
    "menu_medal": "SFX_PLAYER_4",
    "part": "SFX_PLAYER_4",
    "cafe": "SFX_PLAYER_4",
    "cafe_part": "SFX_PLAYER_4",
}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write_text(path, content):
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


# -------- ID allocation --------

def all_used_pcm_ids():
    """全ての TTS バンクファイルから既存の pcm ID を集める。"""
    ids = set()
    paths = {v[2] for v in BANK_CONFIG.values()}
    paths |= {e[2] for chain in BANK_CHAIN.values() for e in chain}
    for path in paths:
        if os.path.exists(path):
            for m in re.findall(r"instrument_pcm_(\d+)", read(path)):
                ids.add(int(m))
    return ids


def next_pcm_id():
    used = all_used_pcm_ids()
    return max(used) + 1 if used else PCM_ID_BASE


def next_song_number(defines_text):
    nums = [int(m) for m in re.findall(r"/\*\s*(\d+)\s*\*/\s*DEFINE_SONG", defines_text)]
    return max(nums) + 1 if nums else 0


def parse_bank_slots(banks_text, bank_name):
    """指定バンクのエントリと位置を返す。"""
    pat = rf"union Instrument {bank_name}\[\]\s*=\s*\{{(.+?)\n}};"
    m = re.search(pat, banks_text, re.DOTALL)
    if not m:
        raise RuntimeError(f"{bank_name} not found in {PATH_INST_BANKS}")
    body = m.group(1)
    entries = re.findall(r"NULL|\{\s*\.\w+\s*=\s*&\w+\s*\}", body)
    return m.start(), m.end(), entries


def render_bank(bank_name, entries):
    real = [e for e in entries if e != "NULL"]
    lines = [f"// {max(len(real),1)} Instruments", f"union Instrument {bank_name}[] = {{"]
    if not real:
        lines.append("    /* 000 */ NULL")
    else:
        for i in range(0, len(real), 4):
            row = real[i:i + 4]
            cells = [f"{e:<32}" for e in row]
            trailing = "," if i + 4 < len(real) else ""
            lines.append(f"    /* {i:03d} */ " + ", ".join(cells).rstrip() + trailing)
    lines.append("};")
    return "\n".join(lines)


def replace_bank_block(banks_text, bank_name, new_block):
    pat = rf"(?://[^\n]*\n)?union Instrument {bank_name}\[\]\s*=\s*\{{.+?\n}};"
    return re.sub(pat, new_block, banks_text, count=1, flags=re.DOTALL)


# -------- MIDI generation --------

def varlen(n):
    out = [n & 0x7F]
    n >>= 7
    while n > 0:
        out.insert(0, (n & 0x7F) | 0x80)
        n >>= 7
    return bytes(out)


# MIDI tempo: 0x061a80 µs/quarter, 24 ticks/quarter → 1 tick ≈ 16.667 ms
_TICK_MS = (0x061a80 / 24) / 1000.0  # ≈ 16.667
NOTE_HOLD_MARGIN_TICKS = 8  # 音声末尾が切れないよう少し長めに保持

M_CONTROLLER_RVB1_WET = 0x4E  # リバーブ送り量。0 で TTS 再生中は全体のリバーブを抑える


def ticks_for_seconds(sec):
    return max(24, int(sec / (_TICK_MS / 1000.0)) + NOTE_HOLD_MARGIN_TICKS)


def make_midi(program, hold_ticks):
    """program の音色を C5 で hold_ticks ぶん鳴らす。
    再生中は CC0x4E=0 でリバーブ送りをゼロにし、読み上げを聞き取りやすくする。
    hold_ticks を音声実長に合わせることで、リバーブ抑制が speech の間だけになる。"""
    mthd = b"MThd" + struct.pack(">IHHH", 6, 1, 2, 24)
    t1 = bytes([
        0x00, 0xff, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08,
        0x00, 0xff, 0x51, 0x03, 0x06, 0x1a, 0x80,
        0x00, 0xff, 0x2f, 0x00,
    ])
    trk1 = b"MTrk" + struct.pack(">I", len(t1)) + t1
    if program > 127:
        raise ValueError(f"MIDI program out of range: {program}")
    d = varlen(hold_ticks)
    t2 = (bytes([0x00, 0xff, 0x06, 0x01, 0x00,
                 0x00, 0xc0, program,
                 0x00, 0xb0, 0x07, 0x7f,
                 0x00, 0xb0, 0x0a, 0x40,
                 0x00, 0xb0, M_CONTROLLER_RVB1_WET, 0x00,
                 0x00, 0x90, 0x3c, 0x7f])
          + d + bytes([0x80, 0x3c, 0x00,
                       0x00, 0xff, 0x2f, 0x00]))
    trk2 = b"MTrk" + struct.pack(">I", len(t2)) + t2
    return mthd + trk1 + trk2


def _wav_seconds(vid):
    import wave as _wave
    p = os.path.join(PATH_SAMPLES, f"{vid}.wav")
    with _wave.open(p) as w:
        return w.getnframes() / w.getframerate()


# -------- File patches --------

def patch_sample_table(vid):
    with open(PATH_SAMPLE_TABLE, encoding="utf-8") as f:
        data = json.load(f)
    wav_name = f"{vid}.wav"
    if any(s["sample"] == wav_name for s in data["samples"]):
        return False
    data["samples"].append({"sample": wav_name, "pitch": "C5"})
    with open(PATH_SAMPLE_TABLE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")
    return True


INSTRUMENT_TEMPLATE = """
extern struct SampleData {vid}_data;
struct InstrumentPCM instrument_pcm_{pcm_id} = {{
    /* Type      */ INSTRUMENT_PCM_ALIGNED,
    /* Key       */ 0x3C,
    /* Fast Read */ FALSE,
    /* Panning   */ 127,
    /* Sample    */ &{vid}_data,
    /* ADSR Init */ 0x7F0000,
    /* ADSR Sus  */ 0x7F0000,
    /* ADSR Atk  */ 0x600000,
    /* ADSR Dec  */ 0x208000,
    /* ADSR Fade */ 0x000000,
    /* ADSR Rel  */ 0x1FC000,
}};
"""

SONG_HEADER_TEMPLATE = """
extern const u8 s_{vid}_mid[];
struct SongHeader s_{vid}_seqData = {{
    /* MIDI Sequence */ s_{vid}_mid,
    /* Sound Player  */ {player},
    /* Bank Number   */ {bank_const},
    /* Volume        */ 127,
    /* Priority      */ 127,
    /* unk8          */ 0x40,
    /* Song Title    */ s_{vid}_seqName,
    /* Song Number   */ {song_num}
}};
"""


def append_instrument(inst_path, vid, pcm_id):
    text = read(inst_path)
    text = text.rstrip() + "\n" + INSTRUMENT_TEMPLATE.format(vid=vid, pcm_id=pcm_id)
    write_text(inst_path, text)


def append_bank_slot(bank_name, pcm_id):
    text = read(PATH_INST_BANKS)
    block_start, block_end, entries = parse_bank_slots(text, bank_name)
    real = [e for e in entries if e != "NULL"]
    new_entry = f"{{ .pcm = &instrument_pcm_{pcm_id} }}"
    real.append(new_entry)
    new_block = render_bank(bank_name, real)
    write_text(PATH_INST_BANKS, text[:block_start] + new_block + text[block_end:])
    return len(real) - 1  # slot index of the new entry


def write_midi(vid, program):
    path = os.path.join(PATH_SEQUENCES, f"s_{vid}.mid")
    hold = ticks_for_seconds(_wav_seconds(vid))
    with open(path, "wb") as f:
        f.write(make_midi(program, hold))


def append_header(vid, bank_const, song_num, player):
    text = read(PATH_HEADERS)
    text = text.rstrip() + "\n" + SONG_HEADER_TEMPLATE.format(
        vid=vid, bank_const=bank_const, song_num=song_num, player=player)
    write_text(PATH_HEADERS, text)


def append_define(vid, song_num, player):
    text = read(PATH_DEFINES)
    text = text.rstrip() + "\n" + f"/* {song_num} */ DEFINE_SONG( &s_{vid}_seqData, {player} )\n"
    write_text(PATH_DEFINES, text)


def append_title(vid):
    text = read(PATH_TITLES)
    text = text.rstrip() + "\n" + f'char s_{vid}_seqName[] = "";\n'
    write_text(PATH_TITLES, text)


def append_seq_data(vid):
    text = read(PATH_SEQ_DATA)
    line = f"extern struct SongHeader s_{vid}_seqData;"
    if line in text:
        return
    pat = r"(extern struct SongHeader [^\n]+;)(\s*\n)"
    matches = list(re.finditer(pat, text))
    if matches:
        last = matches[-1]
        insert_at = last.end(1)
        text = text[:insert_at] + "\n" + line + text[insert_at:]
    else:
        text = text.rstrip() + "\n" + line + "\n"
    write_text(PATH_SEQ_DATA, text)


# -------- TTS voice tables regen (per kind) --------

def regen_voice_tables(phrases):
    """各シーン用の lookup テーブルを生成する。"""
    by_id = {p["id"]: p for p in phrases}

    by_kind = {None: [], "desc": [], "try_again": [], "ok": [], "superb": []}
    for p in phrases:
        if not p.get("level"):
            continue
        k = p.get("kind")
        if k in by_kind:
            by_kind[k].append(p)

    def emit_table(struct_type, table_name, rows):
        lines = [f"static const struct {struct_type} {table_name}[] = {{"]
        for r in rows:
            lines.append(r)
        lines.append("};")
        return "\n".join(lines)

    def sample_of(vid):
        """実際に鳴るサンプルの id（reuse をたどる）。"""
        seen = set()
        while vid in by_id and by_id[vid].get("reuse"):
            if vid in seen:
                raise RuntimeError(f"reuse loop at {vid}")
            seen.add(vid)
            vid = by_id[vid]["reuse"]
        return vid

    def wav_frames(vid):
        """wav の長さを 60fps フレーム数で返す（見つからなければ 90）。"""
        import wave as _wave
        p = os.path.join(PATH_SAMPLES, f"{sample_of(vid)}.wav")
        if not os.path.exists(p):
            return 90
        with _wave.open(p) as w:
            sec = w.getnframes() / w.getframerate()
        return int(round(sec * 60))

    def clips_of(vid):
        """フレーズを (song シンボル, フレーム数) の並びに展開する。
        parts を持つものは各部品の音を順に鳴らす。"""
        p = by_id.get(vid)
        if p is not None and p.get("parts"):
            out = []
            for part in p["parts"]:
                out.extend(clips_of(part))
            return out
        return [(f"s_{vid}_seqData", wav_frames(vid))]

    def phrase_frames(vid):
        return sum(f for _, f in clips_of(vid))

    # level -> name duration in frames
    name_frames = {p["level"]: phrase_frames(p["id"]) for p in by_kind[None]}

    # Emits `<table>_clips_N[]` arrays plus the TtsPhrase table itself.
    def emit_phrase_table(table_name, items, label=lambda p: p["display"]):
        lines = []
        for i, p in enumerate(items):
            cl = ", ".join(f"{{ &{sym}, {fr} }}" for sym, fr in clips_of(p["id"]))
            lines.append(f"static const struct TtsClip {table_name}_clips_{i}[] = {{ {cl} }};")
        lines.append("")
        lines.append(f"static const struct TtsPhrase {table_name}[] = {{")
        for i, p in enumerate(items):
            n = len(clips_of(p["id"]))
            lines.append(f"    /* {i} */ {{ {table_name}_clips_{i}, {n} }},  // {label(p)}")
        lines.append("};")
        lines.append(f"#define {table_name.upper()}_LEN "
                     f"(sizeof({table_name}) / sizeof({table_name}[0]))")
        return "\n".join(lines)

    out = []
    out.append("// Auto-generated by tools/tts/wire.py. Do not hand-edit.")
    out.append("")
    out.append(TTS_STRUCT_DECL)
    out.append("")
    out.append("struct TtsVoiceEntry {")
    out.append("    s32 levelID;")
    out.append("    const struct TtsPhrase *phrase;")
    out.append("};")
    out.append("")

    # Names: one phrase each, so "カラテ家 ２" can reuse the "カラテ家" clip.
    out.append(emit_phrase_table("tts_name_phrases", by_kind[None]))
    out.append("")
    rows = [f"    {{ {p['level']}, &tts_name_phrases[{i}] }},"
            for i, p in enumerate(by_kind[None])]
    out.append(emit_table("TtsVoiceEntry", "tts_voice_table", rows))
    out.append(f"#define TTS_VOICE_TABLE_LEN (sizeof(tts_voice_table) / sizeof(tts_voice_table[0]))")
    out.append("")

    # Desc table: {level, song, delayFrames}
    # delayFrames は「名前を読み終えてから説明文までの間」。名前の長さは
    # 読み上げキューが面倒を見るので、ここは純粋な待ち時間だけを持つ。
    out.append("struct TtsDescEntry {")
    out.append("    s32 levelID;")
    out.append("    struct SongHeader *song;")
    out.append("    s32 delayFrames;")
    out.append("};")
    out.append("")
    rows = []
    for p in by_kind["desc"]:
        delay = DESC_GAP_FRAMES
        rows.append(f"    {{ {p['level']}, &s_{sample_of(p['id'])}_seqData, {delay} }},")
    out.append(emit_table("TtsDescEntry", "tts_desc_table", rows))
    out.append(f"#define TTS_DESC_TABLE_LEN (sizeof(tts_desc_table) / sizeof(tts_desc_table[0]))")
    out.append("")

    # Epilogue table: {level, try_again, ok, superb}
    out.append("struct TtsEpilogueEntry {")
    out.append("    s32 levelID;")
    out.append("    struct SongHeader *tryAgain;")
    out.append("    struct SongHeader *ok;")
    out.append("    struct SongHeader *superb;")
    out.append("};")
    out.append("")

    # Group by level
    ep = {}
    for p in phrases:
        if not p.get("level") or p.get("kind") not in ("try_again", "ok", "superb"):
            continue
        ep.setdefault(p["level"], {})[p["kind"]] = p["id"]

    rows = []
    for lvl in sorted(ep, key=lambda x: (x != "LEVEL_KARATE_MAN", x)):
        d = ep[lvl]
        def ref(k):
            return f"&s_{sample_of(d[k])}_seqData" if k in d else "NULL"
        rows.append(f"    {{ {lvl}, {ref('try_again')}, {ref('ok')}, {ref('superb')} }},")
    out.append(emit_table("TtsEpilogueEntry", "tts_epilogue_table", rows))
    out.append(f"#define TTS_EPILOGUE_TABLE_LEN (sizeof(tts_epilogue_table) / sizeof(tts_epilogue_table[0]))")
    out.append("")

    write_text(PATH_TTS_TABLE, "\n".join(out))

    # Menu tables live in their own files, indexed directly by the scene's own
    # enum, so each scene includes only its own tables (no level enums needed).
    # Kinds that share a path are emitted into that file as separate arrays.
    by_path = {}
    for kind, (path, table_name) in MENU_TABLES.items():
        items = sorted((p for p in phrases if p.get("kind") == kind),
                       key=lambda p: p["index"])
        if items:
            by_path.setdefault(path, []).append((table_name, items))

    for path, tables in by_path.items():
        mout = ["// Auto-generated by tools/tts/wire.py. Do not hand-edit.", "",
                TTS_STRUCT_DECL, ""]
        for table_name, items in tables:
            mout.append(emit_phrase_table(table_name, items))
            mout.append("")
        write_text(path, "\n".join(mout))

    # カフェの会話は、表示される文字列のハッシュで引く。会話データ側に
    # 手を入れず、cafe.c / dialogue.c どちらの文言も同じ表で拾えるようにするため。
    cafe = [p for p in phrases if p.get("kind") == "cafe"]
    cafe_parts = sorted((p for p in phrases if p.get("kind") == "cafe_part"),
                        key=lambda p: p["index"])
    if cafe or cafe_parts:
        cout = ["// Auto-generated by tools/tts/wire.py. Do not hand-edit.", "",
                TTS_STRUCT_DECL, ""]
        if cafe:
            cafe = sorted(cafe, key=lambda p: p["hash"])   # 二分探索できるように
            cout.append(emit_phrase_table("tts_cafe_phrases", cafe,
                                          label=lambda p: p["display"][:40]))
            cout.append("")
            cout.append("struct TtsCafeEntry {")
            cout.append("    u32 hash;")
            cout.append("    const struct TtsPhrase *phrase;")
            cout.append("};")
            cout.append("")
            cout.append("static const struct TtsCafeEntry tts_cafe_table[] = {")
            for i, p in enumerate(cafe):
                cout.append(f"    {{ 0x{p['hash']:08X}, &tts_cafe_phrases[{i}] }},")
            cout.append("};")
            cout.append("#define TTS_CAFE_TABLE_LEN "
                        "(sizeof(tts_cafe_table) / sizeof(tts_cafe_table[0]))")
            cout.append("")
        if cafe_parts:
            cout.append(emit_phrase_table("tts_cafe_part_table", cafe_parts))
            cout.append("")
        write_text(PATH_CAFE_TABLE, "\n".join(cout))


# -------- main --------

# -------- rebuild (drop every TTS entry, then wire from scratch) --------

def strip_all_tts():
    """配線済みの TTS エントリを全て取り除く。
    合成/共有に切り替えて不要になったサンプルが ROM に残り続けるのを防ぐため、
    毎回まっさらから貼り直せるようにしてある。
    TTS の曲は song テーブルの末尾に固まっているので、消して詰め直しても
    既存の曲番号はずれない。"""
    # sample_table.json
    with open(PATH_SAMPLE_TABLE, encoding="utf-8") as f:
        data = json.load(f)
    before = len(data["samples"])
    data["samples"] = [s for s in data["samples"] if not s["sample"].startswith("v_")]
    with open(PATH_SAMPLE_TABLE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")
    print(f"  sample_table: {before} -> {len(data['samples'])}")

    # instrument files: keep only the leading comment block
    inst_paths = {v[2] for v in BANK_CONFIG.values()}
    inst_paths |= {e[2] for chain in BANK_CHAIN.values() for e in chain}
    for path in inst_paths:
        if not os.path.exists(path):
            continue
        head = []
        for line in read(path).splitlines():
            if line.startswith("//") or not line.strip():
                head.append(line)
            else:
                break
        write_text(path, "\n".join(head).rstrip() + "\n")

    # bank arrays: back to a single NULL slot
    banks = read(PATH_INST_BANKS)
    names = {v[0] for v in BANK_CONFIG.values()}
    names |= {e[0] for chain in BANK_CHAIN.values() for e in chain}
    for bank_name in names:
        banks = replace_bank_block(banks, bank_name, render_bank(bank_name, []))
    write_text(PATH_INST_BANKS, banks)

    # song headers: drop each `extern ... s_v_*_mid[];` + its SongHeader block
    headers = read(PATH_HEADERS)
    headers = re.sub(r"\nextern const u8 s_v_\w+_mid\[\];\nstruct SongHeader s_v_\w+_seqData = \{.*?\n\};\n",
                     "\n", headers, flags=re.DOTALL)
    write_text(PATH_HEADERS, headers)

    # song defines / titles / externs
    defines = [l for l in read(PATH_DEFINES).splitlines()
               if not re.search(r"&s_v_\w+_seqData", l)]
    write_text(PATH_DEFINES, "\n".join(defines).rstrip() + "\n")

    titles = [l for l in read(PATH_TITLES).splitlines()
              if not re.match(r"char s_v_\w+_seqName\[\]", l)]
    write_text(PATH_TITLES, "\n".join(titles).rstrip() + "\n")

    seq = [l for l in read(PATH_SEQ_DATA).splitlines()
           if not re.match(r"extern struct SongHeader s_v_\w+_seqData;", l)]
    write_text(PATH_SEQ_DATA, "\n".join(seq).rstrip() + "\n")


def prune_orphan_media(cfg):
    """自前の音源を持たないフレーズの wav / mid を消す。"""
    keep = {p["id"] for p in cfg["phrases"]
            if not p.get("parts") and not p.get("reuse")}
    removed = 0
    for name in os.listdir(PATH_SAMPLES):
        if name.startswith("v_") and name.endswith(".wav"):
            if name[:-4] not in keep:
                os.remove(os.path.join(PATH_SAMPLES, name)); removed += 1
    for name in os.listdir(PATH_SEQUENCES):
        if name.startswith("s_v_") and name.endswith(".mid"):
            if name[2:-4] not in keep:
                os.remove(os.path.join(PATH_SEQUENCES, name)); removed += 1
    print(f"  removed {removed} orphan wav/mid")


def refresh_all_midis():
    """既存の全 TTS MIDI を、現在の program を維持しつつ作り直す
    （リバーブ抑制 + 音声実長に合わせたノート長を反映）。配線は変更しない。"""
    count = 0
    with open(PATH_VOICES, encoding="utf-8") as f:
        cfg = json.load(f)
    ids = [p["id"] for p in cfg["phrases"]]
    for vid in ids:
        mid = os.path.join(PATH_SEQUENCES, f"s_{vid}.mid")
        wav = os.path.join(PATH_SAMPLES, f"{vid}.wav")
        if not (os.path.exists(mid) and os.path.exists(wav)):
            continue
        with open(mid, "rb") as f:
            data = f.read()
        i = data.find(b"\xc0")  # program change
        if i < 0:
            print(f"[SKIP] {vid}: no program change", file=sys.stderr)
            continue
        program = data[i + 1]
        hold = ticks_for_seconds(_wav_seconds(vid))
        with open(mid, "wb") as f:
            f.write(make_midi(program, hold))
        count += 1
    # 名前の長さが変わっていれば desc の delayFrames も更新
    regen_voice_tables(cfg["phrases"])
    print(f"refreshed {count} MIDIs (reverb-duck + per-file note hold) + voice tables")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--refresh-midi", action="store_true",
                        help="既存 MIDI を全て作り直す（リバーブ抑制/ノート長更新）")
    parser.add_argument("--rebuild", action="store_true",
                        help="TTS の配線を一度全部剥がしてから貼り直す（不要サンプルの掃除）")
    args = parser.parse_args()

    if args.refresh_midi:
        refresh_all_midis()
        return

    with open(PATH_VOICES, encoding="utf-8") as f:
        cfg = json.load(f)

    if args.rebuild:
        print("rebuilding TTS wiring from scratch:")
        prune_orphan_media(cfg)
        strip_all_tts()

    headers = read(PATH_HEADERS)
    new_count = 0
    seen_pcm = None

    for phrase in cfg["phrases"]:
        vid = phrase["id"]
        kind = phrase.get("kind")
        # 部品の連結 / 他サンプルの共有で鳴らすものは自前の音源を持たない
        if phrase.get("parts") or phrase.get("reuse"):
            continue
        wav_path = os.path.join(PATH_SAMPLES, f"{vid}.wav")
        if not os.path.exists(wav_path):
            print(f"[SKIP]  {vid}: wav missing", file=sys.stderr)
            continue
        if f"s_{vid}_seqData" in headers:
            continue

        if (kind not in BANK_CONFIG) and (kind not in BANK_CHAIN):
            print(f"[SKIP]  {vid}: unknown kind={kind}", file=sys.stderr)
            continue

        bank_name, bank_const, inst_path = bank_for(kind)

        # allocate
        pcm_id = next_pcm_id()
        defines = read(PATH_DEFINES)
        song_num = next_song_number(defines)

        print(f"[wire]  {vid}  kind={kind or 'name'} bank={bank_name} pcm={pcm_id} song#={song_num}")
        if args.dry_run:
            continue

        player = PLAYER_BY_KIND.get(kind, "SFX_PLAYER_4")
        patch_sample_table(vid)
        append_instrument(inst_path, vid, pcm_id)
        slot = append_bank_slot(bank_name, pcm_id)
        write_midi(vid, slot)
        append_header(vid, bank_const, song_num, player)
        append_define(vid, song_num, player)
        append_title(vid)
        append_seq_data(vid)

        headers = read(PATH_HEADERS)
        new_count += 1

    if not args.dry_run:
        regen_voice_tables(cfg["phrases"])

    print(f"\ndone. newly wired = {new_count}")


if __name__ == "__main__":
    main()
