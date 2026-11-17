/**
 * 「最近项目」标题上方的「传输文字」模块（Tk 版移植）。
 *
 * 单行输入框 + 发送/获取；请求与草稿逻辑在 useDeviceText，这里只负责
 * 焦点链里输入框内部的部分（↑ 到开头、↓ 第一次到末尾、连续第二次进第一张媒体）、
 * 粘贴时的换行压平与首尾空白去除（规则见 paste.ts），以及禁用态展示。
 * 媒体单选/画布焦点切换由 App 通过回调注入。
 */
import { useRef } from "react";
import type {
  ClipboardEvent as ReactClipboardEvent,
  KeyboardEvent as ReactKeyboardEvent,
  RefObject,
} from "react";
import { isCompositionKeyEvent } from "./composition";
import { mergePastedText } from "./paste";

export interface TextTransferPanelProps {
  value: string;
  onChange(next: string): void;
  /** 输入框获得焦点：清除媒体单选（AGENTS 焦点链基线）。 */
  onFocusInput(): void;
  /** 连续第二次 ↓：选中第一张媒体并让输入框失焦；返回是否已处理。 */
  onSelectFirstMedia(): boolean;
  onSend(): void;
  onFetch(): void;
  /** 当前没有可用真实设备 ID（无设备/设备缺少 ID）。 */
  disabled: boolean;
  busy: boolean;
  deviceName: string | null;
  inputRef: RefObject<HTMLInputElement | null>;
}

function SendGlyph() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M21.5 2.5 2.9 9.6l6.2 2.3 2.3 6.2 10.1-15.6Z"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinejoin="round"
      />
      <path d="m9.1 11.9 4.6-4.6" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
    </svg>
  );
}

function FetchGlyph() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M12 3.5v11"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
      <path
        d="m7.4 10.2 4.6 4.6 4.6-4.6"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M4.5 19.5h15"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function TextTransferPanel({
  value,
  onChange,
  onFocusInput,
  onSelectFirstMedia,
  onSend,
  onFetch,
  disabled,
  busy,
  deviceName,
  inputRef,
}: TextTransferPanelProps) {
  /* 连续 ↓ 状态：为空文本或光标不在末尾时第一次 ↓ 只把光标移到末尾。 */
  const downArmedRef = useRef(false);

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    const input = event.currentTarget;
    /* 输入法组合期间按键属于候选词选择：直接放行，不 preventDefault、不发送，
       也不劫持方向键，否则会打断中文/日文输入法的组合。 */
    if (isCompositionKeyEvent(event.nativeEvent.isComposing, event.nativeEvent.keyCode)) {
      downArmedRef.current = false;
      return;
    }
    /* 组合键/Shift 选择不参与焦点链，按普通按键处理并重置连按状态。 */
    if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) {
      downArmedRef.current = false;
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      downArmedRef.current = false;
      input.setSelectionRange(0, 0);
      input.scrollLeft = 0;
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      const end = input.value.length;
      const atEnd =
        (input.selectionStart ?? end) === end && (input.selectionEnd ?? end) === end;
      if (!atEnd || !downArmedRef.current) {
        input.setSelectionRange(end, end);
        input.scrollLeft = input.scrollWidth;
        downArmedRef.current = true;
        return;
      }
      downArmedRef.current = false;
      if (onSelectFirstMedia()) {
        input.blur();
      }
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      downArmedRef.current = false;
      onSend();
      return;
    }
    downArmedRef.current = false;
  };

  /* 粘贴：换行按单行输入框语义压成空格，并去掉输入框首尾空白（不动中间空格）。 */
  const handlePaste = (event: ReactClipboardEvent<HTMLInputElement>) => {
    const input = event.currentTarget;
    const selectionStart = input.selectionStart ?? input.value.length;
    const selectionEnd = input.selectionEnd ?? selectionStart;
    const merged = mergePastedText(
      input.value,
      selectionStart,
      selectionEnd,
      event.clipboardData.getData("text/plain"),
    );
    /* 纯空白（或没有纯文本）不插入任何字符，也不改动已有内容。 */
    event.preventDefault();
    downArmedRef.current = false;
    if (!merged) {
      return;
    }
    if (merged.value !== input.value) {
      input.setRangeText(merged.value, 0, input.value.length, "end");
      onChange(merged.value);
    }
    input.setSelectionRange(merged.caret, merged.caret);
    if (merged.caret === merged.value.length) {
      input.scrollLeft = input.scrollWidth;
    }
  };

  const unavailable = disabled || busy;
  const targetText = busy
    ? "正在请求 · 请稍候"
    : disabled
      ? "连接手机后可传输文字"
      : deviceName
        ? "目标 · " + deviceName
        : "连接手机后可传输文字";

  return (
    <section className="text-transfer" aria-label="传输文字">
      <div className="text-transfer-panel">
        <div className="text-transfer-heading">
          <span className="text-transfer-title">传输文字</span>
          <span className={"text-transfer-target" + (disabled ? " is-muted" : "")}>
            {targetText}
          </span>
        </div>
        <input
          id="device-message-input"
          ref={inputRef}
          className="text-transfer-input"
          type="text"
          value={value}
          disabled={unavailable}
          placeholder={
            disabled ? "连接并选中手机后可传输文字" : "输入要发送到当前手机的文字"
          }
          aria-label="传输文字内容"
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => {
            downArmedRef.current = false;
            onChange(event.currentTarget.value);
          }}
          onFocus={() => {
            downArmedRef.current = false;
            onFocusInput();
          }}
          onMouseDown={() => {
            downArmedRef.current = false;
          }}
          onBlur={() => {
            downArmedRef.current = false;
          }}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
        />
        <div className="text-transfer-actions">
          <button
            type="button"
            className="text-transfer-button"
            onClick={onFetch}
            disabled={unavailable}
            title="获取当前手机上的文字并复制到剪贴板"
          >
            <FetchGlyph />
            获取
          </button>
          <button
            type="button"
            className="text-transfer-button is-primary"
            onClick={onSend}
            disabled={unavailable}
            title="把输入框文字发送到当前手机（Enter）"
          >
            <SendGlyph />
            发送
          </button>
        </div>
      </div>
    </section>
  );
}
