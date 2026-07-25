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


// Queue a phrase, replacing anything not yet spoken.
static void tts_speak(const struct TtsPhrase *phrase) {
    if ((phrase == NULL) || (phrase->count == 0)) {
        sTtsClipCount = 0;
        sTtsClipIndex = 0;
        return;
    }

    sTtsClips = phrase->clips;
    sTtsClipCount = phrase->count;
    sTtsClipIndex = 0;
    sTtsClipTimer = TTS_START_DELAY_FRAMES;
}


// Stop whatever is queued, and silence the clip that is currently sounding.
static void tts_stop(void) {
    if ((sTtsClipIndex > 0) && (sTtsClipIndex <= sTtsClipCount)) {
        stop_sound(sTtsClips[sTtsClipIndex - 1].song);
    }
    sTtsClipCount = 0;
    sTtsClipIndex = 0;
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
