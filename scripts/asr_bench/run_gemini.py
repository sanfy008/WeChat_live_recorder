import sys, time, json
sys.path.insert(0,'.')
import soundfile as sf
from wxlive.gemini_asr import GeminiASR

a,sr=sf.read('output/_asr_bench/bench600.wav',dtype='float32')
t0=time.time()
asr=GeminiASR(model='group/hydrogen', workers=8, correct_after=False)
segs=asr.transcribe(a,sr)
el=time.time()-t0
text=''.join(s['text'] for s in segs)
dur=len(a)/sr
rec={'engine':'gemini-group/hydrogen-w8','infer_s':el,'audio_s':dur,'rtf':el/dur,
     'segments':segs,'full_text':text,'stats':asr.stats}
json.dump(rec,open('output/_asr_bench/out_gemini600.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
print(f'RESULT gemini infer={el:.1f}s rtf={el/dur:.3f} segs={len(segs)} chars={len(text)}')
print('stats',json.dumps(asr.stats,ensure_ascii=False))
