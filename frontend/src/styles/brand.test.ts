import { describe, expect, it } from "vitest";
import brandGuide from "../../../docs/brand/brand-guide.md?raw";
import tokensCss from "../../../docs/brand/tokens.css?raw";
import tokensJson from "../../../docs/brand/tokens.json?raw";

// ── tokens.css와 tokens.json 동기화 ───────────────────────────────────────

interface Leaf {
  $value: string | number;
}
interface Tree {
  [key: string]: Tree | Leaf;
}

const tokens = JSON.parse(tokensJson) as Tree;

function isLeaf(node: Tree | Leaf): node is Leaf {
  return "$value" in node;
}

function at(path: string): Leaf {
  let node: Tree | Leaf = tokens;
  for (const key of path.split(".")) {
    if (isLeaf(node)) throw new Error(`${path}: 토큰 경로가 잘못됐다`);
    const next: Tree | Leaf | undefined = node[key];
    if (next === undefined) throw new Error(`${path}: tokens.json에 없다`);
    node = next;
  }
  if (!isLeaf(node)) throw new Error(`${path}: 값이 아니라 묶음이다`);
  return node;
}

function resolve(value: string | number): string {
  const text = String(value);
  const ref = /^\{(.+)\}$/.exec(text);
  return ref?.[1] === undefined ? text : resolve(at(ref[1]).$value);
}

function leaves(path: string): [string, string][] {
  let node: Tree | Leaf = tokens;
  for (const key of path.split(".")) {
    if (isLeaf(node)) throw new Error(`${path}: 토큰 경로가 잘못됐다`);
    const next: Tree | Leaf | undefined = node[key];
    if (next === undefined) throw new Error(`${path}: tokens.json에 없다`);
    node = next;
  }
  if (isLeaf(node)) throw new Error(`${path}: 묶음이 아니라 값이다`);
  return Object.entries(node).flatMap(([name, leaf]) =>
    isLeaf(leaf) ? [[name, resolve(leaf.$value)] as [string, string]] : [],
  );
}

/** tokens.json이 정의하는 모든 값을 CSS 변수 이름으로 펼친다. 라이트 전용이라 모드 구분이 없다. */
function allVars(): Record<string, string> {
  const vars: Record<string, string> = {};
  const add = (prefix: string, path: string) => {
    for (const [name, value] of leaves(path)) vars[`--${prefix}-${name}`] = value;
  };
  add("color", "color");
  add("font", "font.family");
  add("font-weight", "font.weight");
  add("text", "font.size");
  add("leading", "font.leading");
  add("tracking", "font.tracking");
  add("measure", "font.measure");
  add("space", "space");
  add("radius", "radius");
  add("shadow", "shadow");
  add("motion", "motion.duration");
  add("ease", "motion.easing");
  return vars;
}

function declarations(block: string): Record<string, string> {
  const result: Record<string, string> = {};
  for (const match of block.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    result[match[1] ?? ""] = (match[2] ?? "").replace(/\s+/g, " ").trim();
  }
  return result;
}

const lower = (vars: Record<string, string>) =>
  Object.fromEntries(Object.entries(vars).map(([key, value]) => [key, value.toLowerCase()]));

// 첫 `:root` 블록에 모든 값이 있다(중첩이 없어 `[^}]*`로 읽는다). 뒤의 reduced-motion 블록은 모션 값만 덮어쓴다.
const rootMatch = /^:root\s*\{([^}]*)\}/m.exec(tokensCss);
if (rootMatch?.[1] === undefined) throw new Error("tokens.css에서 :root 블록을 찾지 못했다");
const rootCss = declarations(rootMatch[1]);

describe("tokens.css와 tokens.json", () => {
  it("모든 값이 같다(json에 없는 변수가 css에 없고, css에 없는 값이 json에 없다)", () => {
    expect(lower(rootCss)).toEqual(lower(allVars()));
  });

  it("라이트 전용이다: color-scheme: light이고 data-theme·prefers-color-scheme 분기가 없다", () => {
    expect(tokensCss).toMatch(/color-scheme:\s*light;/);
    expect(tokensCss).not.toMatch(/prefers-color-scheme|data-theme|color-scheme:\s*dark/);
    expect(Object.keys(tokens)).toContain("radius");
  });
});

// ── 대비 기준(brand-guide 8절 대비표와 같은 계산) ─────────────────────────

function lum(hex: string): number {
  const channel = (offset: number) => {
    const c = parseInt(hex.slice(offset, offset + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}

function ratio(a: string, b: string): number {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return ((hi ?? 0) + 0.05) / ((lo ?? 0) + 0.05);
}

const hex = (name: string) => {
  const value = String(at(`color.${name}`).$value);
  if (!/^#[0-9a-fA-F]{6}$/.test(value)) throw new Error(`${name}: hex 색이 아니다(${value})`);
  return value;
};

describe("색 대비 기준", () => {
  const bgs = ["bg", "surface", "surface-sunken", "primary-soft"];

  it("바탕 위 글자·primary·seal·link는 4.5 이상, 테두리·포커스 링은 3 이상이다", () => {
    for (const bg of bgs) {
      for (const fg of ["text", "text-muted", "primary", "seal", "link"]) {
        expect(ratio(hex(fg), hex(bg)), `${fg} / ${bg}`).toBeGreaterThanOrEqual(4.5);
      }
    }
    for (const bg of ["bg", "surface", "surface-sunken"]) {
      for (const fg of ["border", "focus"]) {
        expect(ratio(hex(fg), hex(bg)), `${fg} / ${bg}`).toBeGreaterThanOrEqual(3);
      }
    }
  });

  it("주요 버튼은 primary 바탕 + on-primary 글자, 실행 버튼은 seal 바탕 + on-seal 글자이고 둘 다 4.5 이상이다", () => {
    expect(ratio(hex("on-primary"), hex("primary"))).toBeGreaterThanOrEqual(4.5);
    expect(ratio(hex("on-primary"), hex("primary-hover"))).toBeGreaterThanOrEqual(4.5);
    expect(ratio(hex("on-seal"), hex("seal"))).toBeGreaterThanOrEqual(4.5);
    expect(ratio(hex("on-seal"), hex("seal-hover"))).toBeGreaterThanOrEqual(4.5);
  });

  it("의미 색은 자신의 -soft 바탕 위에서 4.5 이상이다", () => {
    for (const tone of ["info", "warning", "danger", "success", "error"]) {
      expect(
        ratio(hex(tone), hex(`${tone}-soft`)),
        `${tone} / ${tone}-soft`,
      ).toBeGreaterThanOrEqual(4.5);
    }
    expect(ratio(hex("seal"), hex("seal-soft"))).toBeGreaterThanOrEqual(4.5);
  });
});

// ── 화면 코드가 토큰만 쓰는지 ─────────────────────────────────────────────

const cssFiles = import.meta.glob<string>(["/src/**/*.css", "!/src/styles/fonts.css"], {
  query: "?raw",
  import: "default",
  eager: true,
});

const sourceFiles = import.meta.glob<string>(["/src/**/*.{ts,tsx}", "!/src/**/*.test.{ts,tsx}"], {
  query: "?raw",
  import: "default",
  eager: true,
});

function only(files: Record<string, string>, path: string): string {
  const text = files[path];
  if (text === undefined) throw new Error(`${path}를 찾지 못했다`);
  return text;
}

const fontsCss = only(
  import.meta.glob<string>("/src/styles/fonts.css", {
    query: "?raw",
    import: "default",
    eager: true,
  }),
  "/src/styles/fonts.css",
);

function stripComments(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
}

describe("화면 스타일 규칙", () => {
  it("스타일 파일이 있다(공용 컴포넌트와 스타일가이드 포함)", () => {
    expect(Object.keys(cssFiles).length).toBeGreaterThanOrEqual(4);
    expect(Object.keys(cssFiles)).toContain("/src/styles/components.css");
    expect(Object.keys(cssFiles)).toContain("/src/styleguide/styleguide.css");
    expect(Object.keys(sourceFiles)).toContain("/src/styleguide/Styleguide.tsx");
  });

  it("컴포넌트에 hex·rgb·hsl 색을 직접 쓰지 않는다", () => {
    const all = { ...cssFiles, ...sourceFiles };
    for (const [file, text] of Object.entries(all)) {
      const code = stripComments(text);
      expect(code, file).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
      expect(code, file).not.toMatch(/\b(rgb|rgba|hsl|hsla)\(/);
    }
  });

  it("글자 크기·굵기·글꼴은 토큰 변수로만 지정한다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      const code = stripComments(text);
      for (const match of code.matchAll(/font-size:\s*([^;]+);/g)) {
        expect(match[1], file).toMatch(/^var\(--text-/);
      }
      for (const match of code.matchAll(/font-weight:\s*([^;]+);/g)) {
        expect(match[1], file).toMatch(/^var\(--font-weight-/);
      }
      for (const match of code.matchAll(/font-family:\s*([^;]+);/g)) {
        expect(match[1], file).toMatch(/^var\(--font-/);
      }
    }
    for (const [file, text] of Object.entries(sourceFiles)) {
      expect(stripComments(text), file).not.toMatch(/fontSize|fontFamily|style=\{/);
    }
  });

  it("쓰는 글꼴 굵기는 해당 글꼴이 자체 호스팅한 굵기 안에 있다", () => {
    const vars = allVars();
    // 글꼴 이름별로 fonts.css가 호스팅한 굵기
    const shipped = new Map<string, Set<number>>();
    for (const face of fontsCss.matchAll(/@font-face\s*\{([^}]*)\}/g)) {
      const family = /font-family:\s*"([^"]+)"/.exec(face[1] ?? "")?.[1];
      const weight = Number(/font-weight:\s*(\d+);/.exec(face[1] ?? "")?.[1]);
      if (family === undefined) continue;
      shipped.set(family, (shipped.get(family) ?? new Set<number>()).add(weight));
    }
    const everything = new Set([...shipped.values()].flatMap((weights) => [...weights]));
    const familyOf = (token: string) => /"([^"]+)"/.exec(vars[token] ?? "")?.[1] ?? "";
    let checked = 0;
    for (const [file, text] of Object.entries(cssFiles)) {
      // 한계: 글꼴을 같은 규칙에서 지정하지 않으면 상속받는 글꼴을 정규식으로 알 수 없어 전체 호스팅 굵기와만 비교한다.
      // 반대로 `font-family: var(--font-mono|pixel)`처럼 같은 규칙에서 글꼴을 정하면 그 글꼴이 호스팅한 굵기만
      // 허용하므로, 호스팅하지 않은 굵기 토큰(예: pixel에 semibold)은 여기서 실패한다.
      // 규칙 하나(`선택자 { 선언 }`)씩 읽는다. @media 안의 규칙도 안쪽 블록으로 잡힌다.
      for (const rule of stripComments(text).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        const body = rule[2] ?? "";
        const weightToken = /font-weight:\s*var\((--font-weight-[\w-]+)\)/.exec(body)?.[1];
        if (weightToken === undefined) continue;
        const weight = Number(vars[weightToken]);
        const familyToken = /font-family:\s*var\((--font-[\w-]+)\)/.exec(body)?.[1];
        // 글꼴을 같은 규칙에서 정하면 그 글꼴, 아니면 상속받으므로 호스팅한 전체 굵기 안에 있어야 한다.
        const allowed =
          familyToken === undefined
            ? everything
            : (shipped.get(familyOf(familyToken)) ?? new Set());
        expect(allowed.has(weight), `${file} ${(rule[1] ?? "").trim()} ${weightToken}`).toBe(true);
        checked += 1;
      }
    }
    expect(checked).toBeGreaterThan(0);
    expect(shipped.get("Galmuri11")).toEqual(new Set([400]));
  });

  const rule = (css: string, selector: string) =>
    new RegExp(`(?:^|\\})\\s*${selector.replace(/[.:[\]"=-]/g, "\\$&")}\\s*\\{([^}]*)\\}`).exec(
      css,
    )?.[1] ?? "";
  const css = (file: string) => stripComments(only(cssFiles, file));

  it("라이트 전용이다: 화면 CSS에 prefers-color-scheme 분기와 다크 서피스가 없다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      expect(stripComments(text), file).not.toMatch(
        /prefers-color-scheme|surface-dark|color-scheme:\s*dark/,
      );
    }
  });

  it("주요 버튼은 primary 바탕 + on-primary 글자, 도장 버튼은 seal 바탕 + on-seal 글자이고 모두 알약이다", () => {
    const base = css("/src/styles/base.css");
    const primary = rule(base, ".btn-primary");
    expect(primary).toMatch(/background:\s*var\(--color-primary\)/);
    expect(primary).toMatch(/color:\s*var\(--color-on-primary\)/);
    const seal = rule(base, ".btn-seal");
    expect(seal).toMatch(/background:\s*var\(--color-seal\)/);
    expect(seal).toMatch(/color:\s*var\(--color-on-seal\)/);
    expect(rule(base, ".btn")).toMatch(/border-radius:\s*var\(--radius-pill\)/);
    expect(base).not.toMatch(/btn-ink/);
  });

  it("seal 색은 승인 카드 도장 표시(.stamp)와 실행 버튼에만 쓴다", () => {
    const users = Object.entries(cssFiles)
      .filter(([, text]) => stripComments(text).includes("var(--color-seal"))
      .map(([file]) => file)
      .sort();
    expect(users).toEqual([
      "/src/styleguide/styleguide.css", // 색 견본
      "/src/styles/base.css",
      "/src/styles/components.css",
    ]);
    expect(rule(css("/src/styles/components.css"), ".stamp")).toMatch(
      /background:\s*var\(--color-seal\)/,
    );
  });

  it("승인 카드는 흰 카드 + radius-lg + shadow-float이고 머리에 도장 표시와 도장색 실행 버튼이 있다", () => {
    const card = rule(css("/src/approvals/approval.css"), ".approval");
    expect(card).toMatch(/background:\s*var\(--color-surface\)/);
    expect(card).toMatch(/border-radius:\s*var\(--radius-lg\)/);
    expect(card).toMatch(/box-shadow:\s*var\(--shadow-float\)/);
    const tsx = only(sourceFiles, "/src/approvals/ApprovalPanel.tsx");
    expect(tsx).toMatch(/className="stamp"/);
    expect(tsx).toMatch(/btn btn-seal/);
  });

  it("경고 띠는 warning-soft 바탕 + warning 글자이고 되돌릴 수 없는 표시는 danger 글자다", () => {
    const approval = css("/src/approvals/approval.css");
    const alert = rule(approval, ".approval-alert");
    expect(alert).toMatch(/background:\s*var\(--color-warning-soft\)/);
    expect(alert).toMatch(/color:\s*var\(--color-warning\)/);
    expect(rule(approval, ".approval-irreversible")).toMatch(/color:\s*var\(--color-danger\)/);
  });

  it("사이드바는 surface-sunken이고 현재 대화는 primary-soft + 굵은 글자다", () => {
    const conv = css("/src/conversations/conversations.css");
    expect(rule(conv, ".conversation-panel")).toMatch(
      /background:\s*var\(--color-surface-sunken\)/,
    );
    const current = rule(conv, '.conversation-item[aria-current="true"]');
    expect(current).toMatch(/background:\s*var\(--color-primary-soft\)/);
    expect(current).toMatch(/font-weight:\s*var\(--font-weight-semibold\)/);
  });

  it("사용자 말풍선은 primary-soft이고 입력창은 떠 있는 흰 상자다", () => {
    const chat = css("/src/chat/chat.css");
    expect(chat).toMatch(/\.message-user[^{]*\{[^}]*background:\s*var\(--color-primary-soft\)/);
    const box = rule(chat, ".composer-box");
    expect(box).toMatch(/background:\s*var\(--color-surface\)/);
    expect(box).toMatch(/box-shadow:\s*var\(--shadow-float\)/);
  });

  it("대화 드로어: 스크롤하는 패널이 아니라 바깥 틀이 shadow-float를 그린다", () => {
    const conv = css("/src/conversations/conversations.css");
    expect(rule(conv, ".conversation-drawer-frame")).toMatch(/box-shadow:\s*var\(--shadow-float\)/);
    expect(conv).not.toMatch(/\.conversation-(panel|drawer)\s*\{[^}]*box-shadow/);
  });

  it("스타일가이드 색 견본이 tokens.json의 색 토큰과 정확히 같다", () => {
    const css = stripComments(only(cssFiles, "/src/styleguide/styleguide.css"));
    const swatches = [...css.matchAll(/\.sg-swatch\[data-token="([^"]+)"\]/g)].map(
      (m) => m[1] ?? "",
    );
    expect(new Set(swatches).size).toBe(swatches.length);
    expect(new Set(swatches)).toEqual(new Set(leaves("color").map(([name]) => name)));
  });

  it("알림 패널: 포커스를 받는 .notify-panel이 스크롤 컨테이너이고 그림자는 바깥 틀이 그린다", () => {
    const notify = css("/src/notifications/notifications.css");
    expect(rule(notify, ".notify-panel")).toMatch(/overflow-y:\s*auto/);
    expect(rule(notify, ".notify-body")).not.toMatch(/overflow/);
    expect(rule(notify, ".notify-frame")).toMatch(/box-shadow:\s*var\(--shadow-float\)/);
    expect(rule(notify, ".notify-panel")).not.toMatch(/box-shadow/);
    expect(rule(notify, ".notify-badge")).toMatch(/background:\s*var\(--color-primary\)/);
  });

  it("알림 패널: 스크롤 컨테이너의 scroll-padding-top이 sticky 머리 높이 이상이다", () => {
    const css = stripComments(only(cssFiles, "/src/notifications/notifications.css"));
    const panel = /(?:^|\})\s*\.notify-panel\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
    expect(panel).toMatch(/scroll-padding-top:\s*calc\(var\(--space-6\) \+ var\(--space-4\)\)/);
    // 머리 높이: 버튼 최소 높이 space-6 + 위아래 패딩 space-1 둘 + 테두리 1px = 2.5rem + 1px 안쪽이다.
    expect(css).toMatch(/\.notify-head\s*\{[^}]*position:\s*sticky/);
    expect(css).toMatch(/\.notify-head \.btn\s*\{[^}]*min-height:\s*var\(--space-6\)/);
  });

  it("계정 연결·로그인 화면은 bg 바탕이고 카드는 surface + divider 테두리 + radius-lg다", () => {
    const conn = css("/src/connections/connections.css");
    const login = css("/src/session/login.css");
    expect(rule(conn, ".conn")).toMatch(/background:\s*var\(--color-bg\)/);
    expect(rule(login, ".login")).toMatch(/background:\s*var\(--color-bg\)/);
    for (const card of [rule(conn, ".conn-card"), rule(login, ".login-card")]) {
      expect(card).toMatch(/background:\s*var\(--color-surface\)/);
      expect(card).toMatch(/border:\s*1px solid var\(--color-divider\)/);
      expect(card).toMatch(/border-radius:\s*var\(--radius-lg\)/);
    }
  });

  it("옛 레트로 장식(창·재단선·종이 질감·도트)을 쓰지 않는다", () => {
    const old = /\bretro\b|retro-|paper-texture|\bcrop\b|surface-dark|btn-ink|retro-dither/;
    for (const [file, text] of Object.entries({ ...cssFiles, ...sourceFiles })) {
      expect(stripComments(text), file).not.toMatch(old);
    }
  });

  it("포커스 표시를 없애지 않는다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      expect(stripComments(text), file).not.toMatch(/outline:\s*(none|0)\b/);
    }
  });

  it("모션 줄이기 설정을 지원한다", () => {
    const all = Object.values(cssFiles).join("\n");
    expect(all).toContain("prefers-reduced-motion: reduce");
  });

  it("외부 주소를 불러오지 않는다", () => {
    for (const [file, text] of Object.entries({ ...cssFiles, ...sourceFiles })) {
      const code = stripComments(text);
      expect(code, file).not.toMatch(/https?:\/\//);
      expect(code, file).not.toMatch(/@import/);
    }
  });

  it("제품 이름 문자열은 brand.ts 한 곳에만 있다", () => {
    for (const [file, text] of Object.entries(sourceFiles)) {
      if (file === "/src/brand.ts") continue;
      expect(stripComments(text), file).not.toMatch(/Orbit/);
    }
  });

  it("모서리는 0 또는 radius 토큰만 쓴다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      for (const match of stripComments(text).matchAll(/border(?:-[a-z]+)*-radius:\s*([^;]+);/g)) {
        for (const part of (match[1] ?? "").trim().split(/\s+/)) {
          expect(part, file).toMatch(/^(0(px)?|var\(--radius-(sm|md|lg|pill)\)|50%|inherit)$/);
        }
      }
    }
  });

  it("그림자는 none 또는 --shadow-raise·--shadow-float 토큰만 쓴다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      for (const match of stripComments(text).matchAll(/box-shadow:\s*([^;]+);/g)) {
        expect(match[1]?.trim(), file).toMatch(/^(none|var\(--shadow-(raise|float)\))$/);
      }
      expect(stripComments(text), file).not.toMatch(/text-shadow|drop-shadow/);
    }
  });

  it("영문 대문자 변환 라벨을 쓰지 않는다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      expect(stripComments(text), file).not.toMatch(/text-transform:\s*uppercase/);
    }
  });

  it("SVG data URI를 쓰지 않는다", () => {
    for (const [file, text] of Object.entries(cssFiles)) {
      expect(stripComments(text), file).not.toMatch(/data:image/);
    }
  });
});

// ── 자체 호스팅 글꼴 ─────────────────────────────────────────────────────

const FONT_PACKAGES = [
  { folder: "pretendard", pkg: "pretendard" },
  { folder: "inter-tight", pkg: "@fontsource/inter-tight" },
  { folder: "jetbrains-mono", pkg: "@fontsource/jetbrains-mono" },
  { folder: "galmuri", pkg: "galmuri" },
] as const;

const fontFiles = import.meta.glob("/src/styles/fonts/*/*.woff2", {
  query: "?url",
  import: "default",
  eager: true,
});
const fontTexts = import.meta.glob<string>("/src/styles/fonts/*/{LICENSE,LICENSE.txt,README.md}", {
  query: "?raw",
  import: "default",
  eager: true,
});

/** brand-guide.md 8절(리디자인)의 글꼴 표에서 패키지 버전을 읽는다. 표 셀 구분자를 허용한다. */
function guideVersion(pkg: string): string | undefined {
  const section8 = brandGuide.slice(brandGuide.indexOf("## 8."));
  const escaped = pkg.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
  return new RegExp(`\`${escaped}\`\\s*\\|?\\s*(\\d+\\.\\d+\\.\\d+)`).exec(section8)?.[1];
}

describe.each(FONT_PACKAGES)("자체 호스팅 글꼴 $pkg", ({ folder, pkg }) => {
  const prefix = `/src/styles/fonts/${folder}/`;
  const present = Object.keys(fontFiles)
    .filter((path) => path.startsWith(prefix))
    .map((path) => path.slice(prefix.length));
  const referenced = [
    ...fontsCss.matchAll(new RegExp(`url\\("\\./fonts/${folder}/([^"]+\\.woff2)"\\)`, "g")),
  ].map((match) => match[1] ?? "");

  it("fonts.css가 가리키는 파일이 모두 있고 쓰지 않는 파일은 없다", () => {
    expect(referenced.length).toBeGreaterThan(0);
    expect(new Set(present)).toEqual(new Set(referenced));
    expect(referenced.length).toBe(new Set(referenced).size);
  });

  it("라이선스(OFL)를 함께 두고 버전이 브랜드 가이드와 같다", () => {
    const license = fontTexts[`${prefix}LICENSE`] ?? fontTexts[`${prefix}LICENSE.txt`];
    expect(license).toBeDefined();
    expect(license).toMatch(/(SIL )?Open Font License/);
    const version = guideVersion(pkg);
    expect(version, `${pkg} 버전을 brand-guide.md 8절에서 찾지 못했다`).toBeDefined();
    expect(fontTexts[`${prefix}README.md`]).toContain(`**${version ?? ""}**`);
    expect(fontsCss).toContain(`${pkg} ${version ?? ""}`);
  });
});

describe("자체 호스팅 글꼴 공통", () => {
  it("외부 CDN을 쓰지 않고 모든 face가 font-display와 unicode-range를 가진다", () => {
    expect(fontsCss).not.toMatch(/https?:\/\//);
    const faces = fontsCss.match(/@font-face/g)?.length ?? 0;
    expect(faces).toBeGreaterThan(0);
    expect(fontsCss.match(/unicode-range:/g)?.length ?? 0).toBe(faces);
    expect(fontsCss.match(/font-display:\s*swap;/g)?.length ?? 0).toBe(faces);
  });

  it("폴더 밖에 떨어진 글꼴 파일이 없다", () => {
    const total = Object.keys(fontFiles).length;
    const inFolders = FONT_PACKAGES.reduce(
      (sum, { folder }) =>
        sum +
        Object.keys(fontFiles).filter((p) => p.startsWith(`/src/styles/fonts/${folder}/`)).length,
      0,
    );
    expect(inFolders).toBe(total);
  });

  it("토큰의 글꼴 이름이 호스팅한 글꼴과 맞는다", () => {
    const vars = allVars();
    for (const token of ["--font-body", "--font-display", "--font-mono"]) {
      const first = /^"([^"]+)"/.exec(vars[token] ?? "")?.[1];
      expect(fontsCss, token).toContain(`font-family: "${first ?? ""}"`);
    }
  });
});
