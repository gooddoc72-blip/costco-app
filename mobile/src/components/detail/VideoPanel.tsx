'use client';
/**
 * 🎬 AI 상품 영상 (Gemini Omni Flash) — 기획안 화면 아래.
 * 시작 사진(대표 사진 또는 만든 연출사진) + 장면 지시 → 3~15초 mp4. 720p 약 $0.07/초.
 * 영상은 서버에 하루만 둔다 — 내려받아 스마트스토어센터(상품 동영상)·SNS에 직접 올린다.
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { shrinkJpegB64 } from '@/lib/client/ptag';
import { waitJob } from '@/lib/client/nreg';
import { ddesign, Plan, Clip } from '@/lib/client/ddesign';
import { videoToGif } from '@/lib/client/gif';

const inp = 'w-full border border-gray-200 rounded px-2 py-1 text-xs';

async function dataUrlB64(u: string) { return u.split(',')[1] || ''; }

const STEPS = ['recipe', 'howto'];

export default function VideoPanel({ photo, name, plan, disabled, onClip }: {
  photo: File | undefined; name: string; plan: Plan; disabled: boolean;
  onClip?: (i: number, clip: Clip | undefined) => void;
}) {
  const scenes = plan.sections.map((s, i) => ({ i, s })).filter(x => x.s.image);
  const [start, setStart] = useState<string>('photo');          // 'photo' | 섹션 번호(연출사진)
  const [scene, setScene] = useState('');
  const [dur, setDur] = useState(8);
  const [aspect, setAspect] = useState('16:9');
  const [sound, setSound] = useState('music');
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState('');
  const [kind, setKind] = useState('');                         // '' | cook
  const [vid, setVid] = useState<{ id: string; url: string; seconds: number; size_kb: number } | null>(null);
  // 🎞 GIF
  const stepSecs = plan.sections.map((s, i) => ({ i, s })).filter(x => STEPS.includes(x.s.type) && x.s.items.some(t => t.trim()));
  const [gStart, setGStart] = useState(0);
  const [gLen, setGLen] = useState(4);
  const [gW, setGW] = useState(600);
  const [gTo, setGTo] = useState<number>(-1);
  const [gBusy, setGBusy] = useState('');
  const [gif, setGif] = useState<Clip | null>(null);
  useEffect(() => () => { if (vid) URL.revokeObjectURL(vid.url); }, [vid]);

  function fromPlan() {
    const s = plan.sections.find(x => x.type === 'howto') || plan.sections.find(x => x.type === 'lifestyle') || plan.sections[0];
    setScene([s?.visual, s?.title, s?.body || s?.items.join(', ')].filter(x => x && x.trim()).join(' — ').slice(0, 280));
  }

  /** 🍳 조리 단계(레시피·사용법 섹션 항목)를 순서대로 장면에 넣는다 */
  function fromSteps() {
    const s = stepSecs[0]?.s;
    if (!s) return;
    const st = s.items.map(x => x.trim()).filter(Boolean);
    setScene([s.title && `${s.title} 만드는 과정`, ...st.map((x, j) => `${j + 1}) ${x}`), '마지막: 완성된 요리를 그릇에 담은 모습'].filter(Boolean).join(' → ').slice(0, 480));
    setKind('cook');
    if (dur < 10) setDur(10);
  }

  async function make() {
    const cost = (dur * 0.07).toFixed(2);
    if (!confirm(`${dur}초 영상을 만들까요?\n약 $${cost} (720p $0.07/초) · 1~3분 걸립니다.\n포장 글자·모양이 실제와 달라질 수 있으니 꼭 확인하세요.`)) return;
    setBusy('사진 올리는 중…'); setErr('');
    try {
      let image;
      if (start === 'photo') {
        if (!photo) throw new Error('대표 사진이 없습니다');
        image = { name: 'v0.jpg', content_b64: await shrinkJpegB64(photo, 1280) };
      } else {
        const s = plan.sections[Number(start)];
        if (!s?.image) throw new Error('연출사진이 없습니다');
        image = { name: 'v0.jpg', content_b64: await dataUrlB64(s.image) };
      }
      const { job } = await ddesign.video({ image, name, scene, tone: plan.tone, duration: dur, aspect, sound, kind });
      const r = await waitJob<{ id: string; seconds: number; size_kb: number }>(job, setBusy);
      setBusy('영상 받는 중…');
      const blob = await ddesign.videoBlob(r.id);
      setVid({ ...r, url: URL.createObjectURL(blob) }); setGif(null); setGStart(Math.max(0, r.seconds - 4));
    } catch (e) { setErr((e as Error).message); }
    finally { setBusy(''); }
  }

  async function makeGif() {
    if (!vid) return;
    setGBusy('시작…'); setErr('');
    try {
      let w = gW, r = await videoToGif(vid.url, { start: gStart, seconds: gLen, fps: 8, width: w }, setGBusy);
      while (r.bytes > 4_500_000 && w > 360) {                  // 네이버 업로드가 무겁지 않게 — 크면 줄여서 다시
        w -= 120; setGBusy(`용량이 커서 ${w}px로 줄이는 중…`);
        r = await videoToGif(vid.url, { start: gStart, seconds: gLen, fps: 8, width: w }, setGBusy);
      }
      setGif({ img: r.url, w: r.w, h: r.h, kb: Math.round(r.bytes / 1024) });
    } catch (e) { setErr('GIF: ' + (e as Error).message); }
    finally { setGBusy(''); }
  }
  const gTarget = gTo >= 0 ? gTo : (stepSecs[0]?.i ?? plan.sections.length - 1);
  const placed = plan.sections.map((s, i) => ({ i, s })).filter(x => x.s.clip);

  function down() {
    if (!vid) return;
    const a = document.createElement('a');
    a.href = vid.url; a.download = `${(name || 'video').replace(/[\\/:*?"<>|\s]+/g, '_').slice(0, 30)}_${vid.seconds}s.mp4`; a.click();
  }

  return (
    <div className="border-t border-violet-100 pt-2 space-y-2">
      <div className="text-xs font-semibold">🎬 AI 상품 영상 <span className="font-normal text-gray-500">(선택 · 3~15초 · 720p 약 $0.07/초 · Gemini Omni Flash)</span></div>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs text-gray-500">시작 사진
          <select value={start} onChange={e => setStart(e.target.value)} className={inp}>
            <option value="photo">대표 제품 사진</option>
            {scenes.map(x => <option key={x.i} value={x.i}>연출사진 — {x.i + 1}. {x.s.title || x.s.type}</option>)}
          </select>
        </label>
        <label className="text-xs text-gray-500">길이
          <select value={dur} onChange={e => setDur(Number(e.target.value))} className={inp}>
            {[5, 8, 10, 15].map(d => <option key={d} value={d}>{d}초 (약 ${(d * 0.07).toFixed(2)})</option>)}
          </select>
        </label>
        <label className="text-xs text-gray-500">화면 비율
          <select value={aspect} onChange={e => setAspect(e.target.value)} className={inp}>
            <option value="16:9">가로 16:9 (상세페이지·PC)</option>
            <option value="9:16">세로 9:16 (쇼츠·릴스)</option>
          </select>
        </label>
        <label className="text-xs text-gray-500">소리
          <select value={sound} onChange={e => setSound(e.target.value)} className={inp}>
            <option value="music">잔잔한 배경음악</option>
            <option value="ambient">주변 소리만</option>
            <option value="none">거의 무음</option>
          </select>
        </label>
      </div>
      <div className="flex gap-1">
        <textarea value={scene} onChange={e => setScene(e.target.value)} rows={2} className={inp}
          placeholder="장면 — 예: 얼음컵에 1포를 붓고 레몬 슬라이스를 올리는 손, 햇살 드는 테이블, 천천히 다가가는 카메라" />
        <div className="shrink-0 flex flex-col gap-1">
          <button onClick={() => { fromPlan(); setKind(''); }} className="text-xs border border-violet-300 text-violet-800 rounded px-2 py-1">✨ 기획안에서</button>
          {!!stepSecs.length && <button onClick={fromSteps} className="text-xs border border-orange-300 text-orange-800 bg-orange-50 rounded px-2 py-1"
            title="레시피·사용법 섹션의 단계를 순서대로 이어 찍는 조리 영상">🍳 조리 영상</button>}
        </div>
      </div>
      {kind === 'cook' && <div className="text-[10px] text-orange-800">🍳 조리 영상 모드 — 단계를 순서대로, 마지막은 완성된 요리와 포장. 10~15초를 권합니다. 글자(자막)는 넣지 않습니다(단계 글은 🍳 단계 카드가 맡음).
        <button onClick={() => setKind('')} className="underline ml-1">끄기</button></div>}
      <button onClick={make} disabled={!!busy || disabled || (start === 'photo' && !photo)}
        className="w-full bg-violet-700 text-white rounded-lg py-2 text-sm disabled:opacity-40">
        {busy ? `⏳ ${busy}` : vid ? '🔄 영상 다시 만들기' : '🎬 영상 만들기'}
      </button>
      {err && <div className="text-xs text-red-700 bg-red-50 rounded p-2">❌ {err}</div>}
      {vid && (
        <div className="space-y-1">
          <video src={vid.url} controls playsInline className={clsx('w-full rounded border bg-black', aspect === '9:16' && 'max-h-[70vh]')} />
          <div className="flex gap-1 items-center">
            <button onClick={down} className="flex-1 text-xs bg-gray-900 text-white rounded py-1.5">⬇️ 영상 내려받기 ({vid.seconds}초 · {Math.round(vid.size_kb / 102.4) / 10}MB)</button>
          </div>
          {onClip && (
            <div className="border border-dashed border-violet-300 rounded p-2 space-y-1">
              <div className="text-xs font-semibold">🎞 상세페이지에 움직이는 사진(GIF)으로 넣기 <span className="font-normal text-gray-500">(추가 비용 없음 · 휴대폰에서 바로 만듦)</span></div>
              <div className="grid grid-cols-3 gap-1">
                <label className="text-[11px] text-gray-500">시작
                  <select value={gStart} onChange={e => setGStart(Number(e.target.value))} className={inp}>
                    {Array.from({ length: Math.max(1, vid.seconds - 1) }, (_, s) => <option key={s} value={s}>{s}초부터</option>)}
                  </select>
                </label>
                <label className="text-[11px] text-gray-500">길이
                  <select value={gLen} onChange={e => setGLen(Number(e.target.value))} className={inp}>
                    {[3, 4, 5].map(s => <option key={s} value={s}>{s}초</option>)}
                  </select>
                </label>
                <label className="text-[11px] text-gray-500">너비
                  <select value={gW} onChange={e => setGW(Number(e.target.value))} className={inp}>
                    <option value={480}>480px (가벼움)</option>
                    <option value={600}>600px</option>
                    <option value={720}>720px (선명)</option>
                  </select>
                </label>
              </div>
              <button onClick={makeGif} disabled={!!gBusy}
                className="w-full text-xs bg-violet-600 text-white rounded py-1.5 disabled:opacity-40">
                {gBusy ? `⏳ ${gBusy}` : gif ? '🔄 GIF 다시 만들기' : '🎞 GIF 만들기'}
              </button>
              {gif && (
                <div className="space-y-1">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={gif.img} alt="GIF" className="w-full rounded border" />
                  <div className="text-[11px] text-gray-500">{gif.w}×{gif.h} · {gif.kb >= 1024 ? `${(gif.kb / 1024).toFixed(1)}MB` : `${gif.kb}KB`}
                    {gif.kb > 3000 && ' — 큰 편이라 손님 휴대폰에서 늦게 뜰 수 있습니다. 짧게·좁게 다시 만들어 보세요.'}</div>
                  <div className="flex gap-1">
                    <select value={gTarget} onChange={e => setGTo(Number(e.target.value))} className={inp}>
                      {plan.sections.map((s, i) => <option key={i} value={i}>{i + 1}. {s.title || s.type} 섹션 바로 뒤</option>)}
                    </select>
                    <button onClick={() => onClip(gTarget, gif)} className="shrink-0 text-xs bg-gray-900 text-white rounded px-2">상세에 넣기</button>
                  </div>
                </div>
              )}
              {placed.map(x => (
                <div key={x.i} className="text-[11px] text-green-700 flex items-center gap-1">✅ {x.i + 1}. {x.s.title || x.s.type} 뒤에 GIF가 들어가 있습니다 ({x.s.clip!.kb}KB)
                  <button onClick={() => onClip(x.i, undefined)} className="text-gray-500 underline">빼기</button></div>
              ))}
              <div className="text-[10px] text-gray-500">🖼 디자인 미리보기·등록할 때 고른 섹션 바로 다음 장으로 들어갑니다(네이버 상세에서 저절로 반복 재생). 영상의 포장 글자가 실제와 다르면 넣지 마세요.</div>
            </div>
          )}
          <div className="text-[10px] text-gray-500">서버에는 하루만 보관합니다. 스마트스토어센터 › 상품 수정 › 동영상에 직접 올리세요. 영상에는 AI 생성 표시(SynthID)가 들어 있습니다 — 포장 글자·모양이 실제와 다르면 쓰지 마세요.</div>
        </div>
      )}
    </div>
  );
}
