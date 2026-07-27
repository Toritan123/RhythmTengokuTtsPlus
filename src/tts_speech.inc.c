// Shared TTS playback queue.
//
// A phrase is one or more clips played back to back, so short fragments can be
// reused: "ショート 三" is the clip for "ショート" followed by the clip for
// "サン", and "カラテ家 ２" reuses the plain "カラテ家" clip plus "ニ".
// Each clip carries its own length so the next one starts as it finishes.
//
// Included per scene; each translation unit keeps its own queue state.

// Pause before the first clip, so holding a direction doesn't fire a voice on
// every entry passed through.
#define TTS_START_DELAY_FRAMES 18  // ~0.3s at 60fps

static const struct TtsClip *sTtsClips;
static u8 sTtsClipCount;
static u8 sTtsClipIndex;
static s32 sTtsClipTimer;
static u8 sTtsInputsWereEnabled;  // for announcing the selection on entry


// Stop whatever is queued, and silence the clip that is currently sounding.
static void tts_stop(void) {
    if ((sTtsClipIndex > 0) && (sTtsClipIndex <= sTtsClipCount)) {
        stop_sound(sTtsClips[sTtsClipIndex - 1].song);
    }
    sTtsClipCount = 0;
    sTtsClipIndex = 0;
    sTtsClipTimer = 0;
}


// Queue a phrase, replacing anything not yet spoken. The line still sounding is
// cut immediately rather than running on under the opening pause of the new one.
static void tts_speak(const struct TtsPhrase *phrase) {
    tts_stop();

    if ((phrase == NULL) || (phrase->count == 0)) {
        return;
    }

    sTtsClips = phrase->clips;
    sTtsClipCount = phrase->count;
    sTtsClipIndex = 0;
    sTtsClipTimer = TTS_START_DELAY_FRAMES;
}


// Advance the queue; call once per frame.
static void tts_update(void) {
    // Wait out the opening pause, or the clip that is currently sounding. This
    // keeps running past the last clip so tts_is_finished() can become true.
    if (sTtsClipTimer > 0) {
        sTtsClipTimer--;
        return;
    }

    if (sTtsClipIndex >= sTtsClipCount) {
        return;  // nothing left to play
    }

    play_sound(sTtsClips[sTtsClipIndex].song);
    sTtsClipTimer = sTtsClips[sTtsClipIndex].frames;
    sTtsClipIndex++;
}


// TRUE once every clip of the queued phrase has started playing.
static u32 tts_is_finished(void) {
    return (sTtsClipIndex >= sTtsClipCount) && (sTtsClipTimer <= 0);
}


// --- building a phrase at runtime ---
//
// For lines that embed something chosen at runtime — "そうそう、<ゲーム名>で
// パーフェクト だしたんだって！？" — the fixed halves and the name are recorded
// separately and stitched together here.

#define TTS_BUILD_MAX_CLIPS 8

static struct TtsClip sTtsBuildClips[TTS_BUILD_MAX_CLIPS];
static struct TtsPhrase sTtsBuildPhrase = { sTtsBuildClips, 0 };


static void tts_build_reset(void) {
    sTtsBuildPhrase.count = 0;
}


static void tts_build_add(const struct TtsPhrase *phrase) {
    u32 i;

    if (phrase == NULL) {
        return;
    }
    for (i = 0; i < phrase->count; i++) {
        if (sTtsBuildPhrase.count >= TTS_BUILD_MAX_CLIPS) {
            return;
        }
        sTtsBuildClips[sTtsBuildPhrase.count] = phrase->clips[i];
        sTtsBuildPhrase.count++;
    }
}


static void tts_build_speak(void) {
    tts_speak(&sTtsBuildPhrase);
}
