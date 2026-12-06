import sys,time,json
import whisperx
m=whisperx.load_model("small",device="cpu",compute_type="int8",language="zh")
r=m.transcribe("output/_asr_bench/bench120.wav",batch_size=8,language="zh",print_progress=False)
t0=time.time()
am,meta=whisperx.load_align_model(language_code="zh",device="cpu")
load=time.time()-t0
t1=time.time()
al=whisperx.align(r["segments"],am,meta,"output/_asr_bench/bench120.wav",device="cpu",return_char_alignments=False)
el=time.time()-t1
out=[]
for s in al["segments"]:
    ws=[(w.get("word"),round(w.get("start",0),2),round(w.get("end",0),2)) for w in s.get("words",[])]
    out.append({"start":round(s["start"],2),"end":round(s["end"],2),"text":s["text"],"words":ws})
json.dump({"align_load_s":load,"align_s":el,"segments":out},open("output/_asr_bench/out_align120.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
print(f"RESULT align_load={load:.1f}s align={el:.1f}s words={sum(len(s['words']) for s in out)}")
