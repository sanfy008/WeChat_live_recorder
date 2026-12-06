import sys, time, json, os
import whisperx

model_name = sys.argv[1] if len(sys.argv)>1 else "small"
audio = sys.argv[2] if len(sys.argv)>2 else "output/_asr_bench/bench120.wav"
out = sys.argv[3] if len(sys.argv)>3 else f"output/_asr_bench/out_wx_{model_name}.json"
batch = int(sys.argv[4]) if len(sys.argv)>4 else 8

t0=time.time()
m = whisperx.load_model(model_name, device="cpu", compute_type="int8", language="zh")
load_s = time.time()-t0

t1=time.time()
r = m.transcribe(audio, batch_size=batch, language="zh", print_progress=False)
infer_s = time.time()-t1

segs=[{"start":s["start"],"end":s["end"],"text":s["text"]} for s in r["segments"]]
text="".join(s["text"] for s in segs)
dur=segs[-1]["end"] if segs else 0
rec={"engine":f"whisperx-{model_name}-int8","load_s":load_s,"infer_s":infer_s,
     "audio_s":dur,"segments":segs,"full_text":text,
     "rtf": infer_s/dur if dur else 0, "chars":len(text),
     "density": len(text)/dur if dur else 0}
json.dump(rec, open(out,"w",encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"RESULT model={model_name} load={load_s:.1f}s infer={infer_s:.1f}s dur={dur:.1f}s rtf={rec['rtf']:.3f} segs={len(segs)} chars={len(text)} density={rec['density']:.2f}")
