'use client';
/** 보유자 고르기 — 이름이나 아이디를 쳐서 찾는다(첫 사람이 기본으로 잡히지 않게 비워 둔다). */
import { useMemo, useState } from 'react';

export type UserOpt = { username: string; name: string };

export default function OwnerPicker({ users, value, onChange, label = '보유자 (구매자)' }: {
  users: UserOpt[]; value: string; onChange: (u: string) => void; label?: string;
}) {
  const [q, setQ] = useState('');
  const hits = useMemo(() => {
    const k = q.trim().toLowerCase();
    if (!k) return [];
    return users.filter(u => u.name.toLowerCase().includes(k) || u.username.toLowerCase().includes(k)).slice(0, 8);
  }, [q, users]);
  const name = users.find(u => u.username === value)?.name || value;
  return (
    <div className="relative">
      <label>{label}
        <input className="border rounded px-2 py-1.5 text-sm w-full" value={value ? `${name} (${value})` : q}
          onChange={e => { onChange(''); setQ(e.target.value); }} placeholder="이름 입력 — 예: 김미진" />
      </label>
      {!value && hits.length > 0 && (
        <div className="absolute z-10 bg-white border rounded shadow w-full mt-1">
          {hits.map(u => (
            <button key={u.username} onClick={() => { onChange(u.username); setQ(''); }}
              className="block w-full text-left px-2 py-1.5 hover:bg-gray-100">{u.name} <span className="text-gray-400">({u.username})</span></button>
          ))}
        </div>
      )}
    </div>
  );
}
