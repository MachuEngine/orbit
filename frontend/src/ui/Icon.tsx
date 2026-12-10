import type { ReactNode } from "react";

export type IconName =
  | "info"
  | "warning"
  | "ban"
  | "success"
  | "error"
  | "clock"
  | "bell"
  | "chevron"
  | "close"
  | "mic"
  | "plus"
  | "send"
  | "logout";

const SHAPES: Record<IconName, ReactNode> = {
  logout: (
    <>
      <path d="M8 3H4v14h4M8 10h9M14 7l3 3-3 3" strokeLinecap="round" strokeLinejoin="round" />
    </>
  ),
  info: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 9v5M10 6.2v.1" strokeLinecap="round" />
    </>
  ),
  warning: (
    <>
      <path d="M10 2.5 18 16.5H2z" strokeLinejoin="round" />
      <path d="M10 8v4M10 14.2v.1" strokeLinecap="round" />
    </>
  ),
  ban: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M4.7 15.3 15.3 4.7" />
    </>
  ),
  success: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="m6.5 10.3 2.3 2.3 4.7-5" strokeLinecap="round" strokeLinejoin="round" />
    </>
  ),
  error: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="m7.5 7.5 5 5M12.5 7.5l-5 5" strokeLinecap="round" />
    </>
  ),
  bell: (
    <>
      <path
        d="M5 14.5h10l-1.2-1.7V9a3.8 3.8 0 0 0-7.6 0v3.8z"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      <path d="M8.4 16.8a1.8 1.8 0 0 0 3.2 0" strokeLinecap="round" />
    </>
  ),
  mic: (
    <>
      <rect x="7.5" y="2.5" width="5" height="9" rx="2.5" />
      <path d="M4.8 9.5a5.2 5.2 0 0 0 10.4 0M10 14.7v2.8" strokeLinecap="round" />
    </>
  ),
  plus: <path d="M10 4v12M4 10h12" strokeLinecap="round" />,
  send: <path d="M10 16V4M5 9l5-5 5 5" strokeLinecap="round" strokeLinejoin="round" />,
  chevron: <path d="m5 7.5 5 5 5-5" strokeLinecap="round" strokeLinejoin="round" />,
  close: <path d="m5 5 10 10M15 5 5 15" strokeLinecap="round" />,
  clock: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 5.8V10l2.8 1.8" strokeLinecap="round" />
    </>
  ),
};

/** 장식용 아이콘. 뜻은 옆의 글자가 전하므로 화면낭독기에는 숨긴다. 색은 글자색을 따른다. */
export function Icon({ name }: { name: IconName }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      aria-hidden="true"
      focusable="false"
    >
      {SHAPES[name]}
    </svg>
  );
}
