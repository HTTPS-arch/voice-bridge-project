import asyncio
import logging

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import JobContext, WorkerOptions, cli

from phone_stt import transcribe_audio
from translator import translate_text

load_dotenv()

logger = logging.getLogger("voicebridge")
logging.basicConfig(level=logging.INFO)

# Audio configuration
RATE = 16000            # Whisper expects 16 kHz
SPEECH_RMS = 500        # loudness that counts as speech
SILENCE_SECS = 0.8      # pause that ends a sentence
MIN_SECS = 0.4          # ignore clips shorter than this


async def listen(track: rtc.Track, queue: asyncio.Queue):
    """Read the caller's audio: play it on the laptop and cut it into sentences."""
    stream = rtc.AudioStream(track, sample_rate=RATE, num_channels=1)

    speaker = None
    try:
        speaker = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16")
        speaker.start()
        logger.info("Laptop speaker is open: %s",
                    sd.query_devices(kind="output")["name"])
    except Exception:
        logger.exception("Could not open the laptop speaker (continuing without it)")
        speaker = None

    buf, speaking, silent = [], False, 0
    try:
        async for event in stream:
            samples = np.frombuffer(event.frame.data, dtype=np.int16)

            if speaker is not None:
                await asyncio.to_thread(speaker.write, samples.reshape(-1, 1).copy())

            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
            if rms > SPEECH_RMS:
                speaking, silent = True, 0
                buf.append(samples)
            elif speaking:
                buf.append(samples)
                silent += len(samples)
                if silent > SILENCE_SECS * RATE:
                    audio = np.concatenate(buf)
                    buf, speaking, silent = [], False, 0
                    if len(audio) > MIN_SECS * RATE:
                        queue.put_nowait(audio)
    finally:
        if speaker is not None:
            speaker.stop()
            speaker.close()


async def mic_to_call(audio_source: rtc.AudioSource):
    """Send the laptop microphone into the call."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()

    def callback(indata, frames, time_info, status):
        loop.call_soon_threadsafe(q.put_nowait, indata[:, 0].copy())

    try:
        stream = sd.InputStream(samplerate=48000, channels=1, dtype="int16",
                                blocksize=480, callback=callback)
        stream.start()
    except Exception:
        logger.exception("Could not open the laptop microphone")
        return

    logger.info("Laptop microphone is live on the call: %s",
                sd.query_devices(kind="input")["name"])
    try:
        while True:
            samples = await q.get()
            frame = rtc.AudioFrame.create(48000, 1, len(samples))
            np.copyto(np.frombuffer(frame.data, dtype=np.int16), samples)
            await audio_source.capture_frame(frame)
    finally:
        stream.stop()
        stream.close()


async def stt_worker(queue: asyncio.Queue):
    """Transcribe each sentence, then translate it."""
    while True:
        audio = await queue.get()
        try:
            text, conf, secs = await asyncio.to_thread(transcribe_audio, audio)
            if not text:
                continue
            logger.info('Heard (%.0f%%, %.1fs): "%s"', conf, secs, text)

            translated, t_secs = await asyncio.to_thread(translate_text, text, "de")
            logger.info('Translated (%.2fs): "%s"', t_secs, translated)
        except Exception:
            logger.exception("Speech pipeline failed")
        finally:
            queue.task_done()


async def entrypoint(ctx: JobContext):
    await ctx.connect()
    logger.info("Joined room: %s", ctx.room.name)

    audio_source = rtc.AudioSource(sample_rate=48000, num_channels=1)
    tasks = set()
    queue: asyncio.Queue = asyncio.Queue()
    answered = asyncio.Event()

    worker_task = asyncio.create_task(stt_worker(queue))
    tasks.add(worker_task)
    worker_task.add_done_callback(tasks.discard)

    @ctx.room.on("participant_attributes_changed")
    def on_attrs(changed, p):
        if "sip.callStatus" in changed:
            logger.info("Call status -> %s", p.attributes.get("sip.callStatus"))

    @ctx.room.on("room_metadata_changed")
    def on_meta(old_metadata, new_metadata):
        if new_metadata == "answer":
            answered.set()

    @ctx.room.on("track_subscribed")
    def on_track(track, publication, participant):
        if (
            track.kind == rtc.TrackKind.KIND_AUDIO
            and participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
        ):
            logger.info("Receiving audio from %s", participant.identity)
            t = asyncio.create_task(listen(track, queue))
            tasks.add(t)
            t.add_done_callback(tasks.discard)

    try:
        caller = await ctx.wait_for_participant()
    except RuntimeError:
        logger.info("Caller hung up before the call was answered")
        return
    logger.info("Incoming call from %s - waiting for answer", caller.identity)

    if ctx.room.metadata == "answer":
        answered.set()
    await answered.wait()

    audio_track = rtc.LocalAudioTrack.create_audio_track("bridge-audio", audio_source)
    await ctx.room.local_participant.publish_track(
        audio_track,
        rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
    )
    logger.info("Call answered - published audio track")

    mic_task = asyncio.create_task(mic_to_call(audio_source))
    tasks.add(mic_task)
    mic_task.add_done_callback(tasks.discard)


if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, agent_name="Agent 2"))