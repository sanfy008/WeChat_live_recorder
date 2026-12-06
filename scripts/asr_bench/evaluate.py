# -*- coding: utf-8 -*-
"""ASR 结果对比评估。
指标分层（对应 MEMORY.md §1.3 结构层 vs 内容层）：
  结构层：字数、句数、时长覆盖、标点、繁简、重复
  内容层：CER vs 参考、领域词命中、数字规范化
"""
import json, re, sys, unicodedata
from difflib import SequenceMatcher

sys.stdout.reconfigure(encoding='utf-8')

CJK = re.compile(r'[\u4e00-\u9fff]')
PUNCT = set('，。！？；：、,.!?;:')
TRAD_SAMPLE = set('級師階體聯繫韓實習題詞彙為這個說們來時會後學國書點當經過發現應該樣種對開關無關係')


def norm(t):
    t = unicodedata.normalize('NFKC', t)
    t = re.sub(r'<\|[^|]+\|>', '', t)
    t = re.sub(r'[\s\u3000]+', '', t)
    return t


def cer(ref, hyp):
    """字级 CER，只算汉字+数字+字母，忽略标点。"""
    def clean(x):
        return ''.join(c for c in norm(x) if CJK.match(c) or c.isdigit() or c.isalpha())
    r, h = clean(ref), clean(hyp)
    if not r:
        return float('nan')
    sm = SequenceMatcher(None, r, h, autojunk=False)
    # 用编辑距离
    import difflib
    m = sm.get_matching_blocks()
    same = sum(b.size for b in m)
    dist = max(len(r), len(h)) - same
    return dist / len(r)


def metrics(rec, ref_text=None):
    txt = rec['full_text']
    segs = rec.get('segments') or []
    dur = rec.get('audio_s') or (segs[-1]['end'] if segs else 0)
    cjk = len(CJK.findall(txt))
    nseg = len(segs)
    # 标点
    npunct = sum(1 for c in txt if c in PUNCT)
    # 繁简：统计常见繁体字
    ntr = sum(1 for c in txt if c in TRAD_SAMPLE)
    # 重复循环：找连续重复 8 字以上的片段
    rep = 0
    for i in range(len(txt) - 16):
        u = txt[i:i+8]
        if txt[i+8:i+16] == u:
            rep += 1
    # 句长分布
    lens = [len(CJK.findall(s['text'])) for s in segs] or [0]
    out = {
        'engine': rec['engine'],
        'audio_s': round(dur, 1),
        'infer_s': round(rec.get('infer_s', 0), 1),
        'rtf': round(rec.get('rtf', 0), 3),
        'cjk_chars': cjk,
        'density_cjk_per_s': round(cjk/dur, 2) if dur else 0,
        'segments': nseg,
        'avg_seg_chars': round(sum(lens)/len(lens), 1),
        'max_seg_chars': max(lens),
        'punct_count': npunct,
        'punct_per_100': round(npunct/cjk*100, 1) if cjk else 0,
        'trad_chars': ntr,
        'repeat_loops': rep,
    }
    if ref_text:
        out['cer_vs_ref'] = round(cer(ref_text, txt), 4)
        out['sim_vs_ref'] = round(SequenceMatcher(None, norm(ref_text), norm(txt), autojunk=False).ratio(), 4)
    return out


if __name__ == '__main__':
    files = sys.argv[1:]
    ref = open('output/_asr_bench/ref_gemini_raw_600.txt', encoding='utf-8').read()
    rows = []
    for f in files:
        rec = json.load(open(f, encoding='utf-8'))
        rows.append(metrics(rec, ref if rec['audio_s'] > 500 else None))
    keys = ['engine','audio_s','infer_s','rtf','cjk_chars','density_cjk_per_s','segments',
            'avg_seg_chars','max_seg_chars','punct_per_100','trad_chars','repeat_loops',
            'cer_vs_ref','sim_vs_ref']
    w = max(len(str(r.get(k,'-'))) for r in rows for k in keys)
    print(' | '.join(k.ljust(min(len(k),14)) for k in keys))
    for r in rows:
        print(' | '.join(str(r.get(k,'-')).ljust(min(len(k),14)) for k in keys))
