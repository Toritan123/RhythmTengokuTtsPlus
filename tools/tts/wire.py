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
# Index-based menu tables: kind -> (output file, C array name).
# Each gets its own file so the scene only pulls in what it needs.
MENU_TABLES = {
    "menu_main":    (os.path.join(REPO, "data", "scenes", "main_menu", "tts_voices.inc.c"),
                     "tts_main_menu_table"),
    "menu_options": (os.path.join(REPO, "data", "scenes", "options", "tts_voices.inc.c"),
                     "tts_options_table"),
}

PCM_ID_BASE = 5000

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
}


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
    for _, _, path in BANK_CONFIG.values():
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
    """3種類のテーブルを1ファイルに生成: names / descs / epilogue"""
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

    def wav_frames(vid):
        """wav の長さを 60fps フレーム数で返す（見つからなければ 90）。"""
        import wave as _wave
        p = os.path.join(PATH_SAMPLES, f"{vid}.wav")
        if not os.path.exists(p):
            return 90
        with _wave.open(p) as w:
            sec = w.getnframes() / w.getframerate()
        return int(round(sec * 60))

    # level -> name duration in frames
    name_frames = {p["level"]: wav_frames(p["id"]) for p in by_kind[None]}

    out = []
    out.append("// Auto-generated by tools/tts/wire.py. Do not hand-edit.")
    out.append("")
    out.append("struct TtsVoiceEntry {")
    out.append("    s32 levelID;")
    out.append("    struct SongHeader *song;")
    out.append("};")
    out.append("")

    # Names table (existing name)
    rows = [f"    {{ {p['level']}, &s_{p['id']}_seqData }}," for p in by_kind[None]]
    out.append(emit_table("TtsVoiceEntry", "tts_voice_table", rows))
    out.append(f"#define TTS_VOICE_TABLE_LEN (sizeof(tts_voice_table) / sizeof(tts_voice_table[0]))")
    out.append("")

    # Desc table: {level, song, delayFrames}
    # delayFrames = 名前の長さ + 60 (1秒) — 名前が鳴り終わって1秒後に説明文が鳴る
    out.append("struct TtsDescEntry {")
    out.append("    s32 levelID;")
    out.append("    struct SongHeader *song;")
    out.append("    s32 delayFrames;")
    out.append("};")
    out.append("")
    rows = []
    for p in by_kind["desc"]:
        delay = name_frames.get(p["level"], 66) + 60
        rows.append(f"    {{ {p['level']}, &s_{p['id']}_seqData, {delay} }},")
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
            return f"&s_{d[k]}_seqData" if k in d else "NULL"
        rows.append(f"    {{ {lvl}, {ref('try_again')}, {ref('ok')}, {ref('superb')} }},")
    out.append(emit_table("TtsEpilogueEntry", "tts_epilogue_table", rows))
    out.append(f"#define TTS_EPILOGUE_TABLE_LEN (sizeof(tts_epilogue_table) / sizeof(tts_epilogue_table[0]))")
    out.append("")

    write_text(PATH_TTS_TABLE, "\n".join(out))

    # Menu tables live in their own files, indexed directly by the scene's own
    # enum, so each scene includes only its own table (no level enums needed).
    for kind, (path, table_name) in MENU_TABLES.items():
        items = sorted((p for p in phrases if p.get("kind") == kind),
                       key=lambda p: p["index"])
        if not items:
            continue
        mout = ["// Auto-generated by tools/tts/wire.py. Do not hand-edit.", ""]
        mout.append(f"static struct SongHeader *const {table_name}[] = {{")
        mout += [f"    /* {p['index']} */ &s_{p['id']}_seqData,  // {p['display']}"
                 for p in items]
        mout.append("};")
        mout.append(f"#define {table_name.upper()}_LEN "
                    f"(sizeof({table_name}) / sizeof({table_name}[0]))")
        mout.append("")
        write_text(path, "\n".join(mout))


# -------- main --------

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
    args = parser.parse_args()

    if args.refresh_midi:
        refresh_all_midis()
        return

    with open(PATH_VOICES, encoding="utf-8") as f:
        cfg = json.load(f)

    headers = read(PATH_HEADERS)
    new_count = 0
    seen_pcm = None

    for phrase in cfg["phrases"]:
        vid = phrase["id"]
        kind = phrase.get("kind")
        wav_path = os.path.join(PATH_SAMPLES, f"{vid}.wav")
        if not os.path.exists(wav_path):
            print(f"[SKIP]  {vid}: wav missing", file=sys.stderr)
            continue
        if f"s_{vid}_seqData" in headers:
            continue

        if kind not in BANK_CONFIG:
            print(f"[SKIP]  {vid}: unknown kind={kind}", file=sys.stderr)
            continue

        bank_name, bank_const, inst_path = BANK_CONFIG[kind]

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
