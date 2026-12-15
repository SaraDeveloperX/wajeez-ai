"use client";

import {
  useLayoutEffect,
  useRef,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { gsap } from "gsap";
import { APP_COPY } from "@/lib/copy";
import type { ChatMessage } from "@/types/wajeez";
import SourceList from "./SourceList";

interface AskWajeezPanelProps {
  chatMessages: ChatMessage[];
  chatInput: string;
  setChatInput: (value: string) => void;
  chatLoading: boolean;
  suggestedPrompts: readonly string[];
  onSuggestedPrompt: (prompt: string) => void;
  onSend: () => void;
  chatEndRef: RefObject<HTMLDivElement | null>;
  inputRef: RefObject<HTMLTextAreaElement | null>;
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

type TextDirection = "ltr" | "rtl";

const RTL_STRONG_CHARACTER =
  /[\u0591-\u07ff\ufb1d-\ufdff\ufe70-\ufefc]/;
const LTR_STRONG_CHARACTER = /[A-Za-z]/;

function getTextDirection(value: string, fallback: TextDirection = "ltr"): TextDirection {
  const trimmed = value.trim();
  if (!trimmed) return fallback;

  const rtlIndex = trimmed.search(RTL_STRONG_CHARACTER);
  const ltrIndex = trimmed.search(LTR_STRONG_CHARACTER);

  if (rtlIndex === -1 && ltrIndex === -1) return fallback;
  if (rtlIndex !== -1 && (ltrIndex === -1 || rtlIndex < ltrIndex)) return "rtl";

  return "ltr";
}

function languageForDirection(direction: TextDirection) {
  return direction === "rtl" ? "ar" : "en";
}

function getMessageKey(message: ChatMessage, index: number) {
  return message.id ?? `${message.role}-${index}-${message.content.slice(0, 80)}`;
}

const focusRing = cn(
  "focus-visible:outline-none",
  "focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]",
  "focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--result-page-bg)]",
);

function SectionEyebrow({ children }: { children: string }) {
  return (
    <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">
      {children}
    </p>
  );
}

function PromptButton({
  prompt,
  onClick,
}: {
  prompt: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={prompt}
      className={cn(
        "group min-h-11 min-w-0 rounded-[11px] border border-[var(--result-border)] bg-[var(--result-card-bg)] px-4 py-3 text-start",
        "transition-[border-color,background-color] duration-150",
        "hover:border-[var(--result-border-strong)] hover:bg-[var(--result-card-bg-soft)] active:bg-[var(--result-surface-soft)]",
        focusRing,
      )}
    >
      <span className="block line-clamp-2 font-brand text-[13px] font-semibold leading-[1.45] tracking-[-0.01em] text-[var(--result-text)]">
        {prompt}
      </span>
    </button>
  );
}

function SuggestedPrompts({
  prompts,
  onSuggestedPrompt,
}: {
  prompts: string[];
  onSuggestedPrompt: (prompt: string) => void;
}) {
  if (prompts.length === 0) return null;

  return (
    <div className="bg-[var(--status-neutral-bg)] px-5 py-4 sm:px-7 lg:px-8">
      <SectionEyebrow>{APP_COPY.ask.prompts}</SectionEyebrow>

      <div className="mt-3 grid gap-2 ">
        {prompts.map((prompt) => (
          <PromptButton
            key={prompt}
            prompt={prompt}
            onClick={() => onSuggestedPrompt(prompt)}
          />
        ))}
      </div>
    </div>
  );
}

function LoadingBubble() {
  return (
    <div
      className="flex justify-start"
      aria-live="polite"
    >
      <div className="max-w-[760px] rounded-[12px] bg-[var(--result-surface-soft)] px-4 py-3">
        <div className="flex items-center gap-2">
          <span
            aria-hidden="true"
            className="h-2 w-2 rounded-full bg-[var(--result-border-strong)]"
          />

          <p className="font-brand text-[13px] font-medium leading-[1.55] text-[var(--result-muted)]">
            {APP_COPY.ask.thinking}
          </p>
        </div>
      </div>
    </div>
  );
}

function MessageBubble({
  message,
  fallbackDirection,
}: {
  message: ChatMessage;
  fallbackDirection: TextDirection;
}) {
  const isUser = message.role === "user";
  const warnings = Array.isArray(message.warnings) ? message.warnings : [];
  const messageDirection = getTextDirection(message.content, fallbackDirection);
  const messageLanguage = languageForDirection(messageDirection);

  return (
    <article
      data-gsap-chat-message
      data-chat-role={isUser ? "user" : "assistant"}
      className={cn(
        "flex min-w-0",
        isUser ? "justify-end" : "justify-start",
      )}
    >
      <div
        className={cn(
          "min-w-0",
          isUser
            ? "max-w-[88%] rounded-[16px] bg-[var(--button-bg)] px-4 py-3 text-[var(--button-text)] shadow-[0_10px_26px_color-mix(in_srgb,var(--shadow-color)_12%,transparent)] sm:max-w-[760px]"
            : "w-full max-w-[820px] bg-[var(--result-card-bg)] px-1 py-2 text-[var(--result-text)]",
        )}
      >
        <p
          className={cn(
            "font-brand text-[10px] font-bold uppercase leading-none tracking-[0.12em]",
            isUser ? "text-[var(--button-text-muted)]" : "text-[var(--result-label)]",
          )}
        >
          {isUser ? APP_COPY.ask.user : APP_COPY.ask.assistant}
        </p>

        <p
          dir={messageDirection}
          lang={messageLanguage}
          className={cn(
            "mt-2 whitespace-pre-wrap break-words text-start font-brand text-[13.5px] leading-[1.65] [unicode-bidi:plaintext]",
            isUser ? "text-[var(--button-text)]" : "text-[var(--result-text)]",
          )}
        >
          {message.content}
        </p>

        {!isUser && warnings.length > 0 ? (
          <div className="mt-3 border-l border-[var(--result-border)] pl-3">
            {warnings.slice(0, 2).map((warning, index) => {
              const warningDirection = getTextDirection(warning, fallbackDirection);
              const warningLanguage = languageForDirection(warningDirection);

              return (
                <p
                  key={`${warning}-${index}`}
                  dir={warningDirection}
                  lang={warningLanguage}
                  className="font-brand text-[12px] leading-[1.55] text-start text-[var(--result-muted)] [unicode-bidi:plaintext]"
                >
                  {warning}
                </p>
              );
            })}
          </div>
        ) : null}

        {!isUser ? <SourceList sources={message.sources ?? []} /> : null}
      </div>
    </article>
  );
}

function SendIcon() {
  return (
    <svg
      className="h-4 w-4"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M10 15.5v-11" />
      <path d="m5.5 9 4.5-4.5L14.5 9" />
    </svg>
  );
}

function ComposerSpinner() {
  return (
    <svg
      className="h-4 w-4 animate-spin"
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
    >
      <circle
        cx="10"
        cy="10"
        r="7"
        stroke="currentColor"
        strokeOpacity="0.24"
        strokeWidth="2"
      />
      <path
        d="M17 10a7 7 0 0 0-7-7"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
      />
    </svg>
  );
}

function ChatComposer({
  chatInput,
  setChatInput,
  chatLoading,
  canSend,
  inputRef,
  onSend,
}: {
  chatInput: string;
  setChatInput: (value: string) => void;
  chatLoading: boolean;
  canSend: boolean;
  inputRef: RefObject<HTMLTextAreaElement | null>;
  onSend: () => void;
}) {
  const inputDirection = getTextDirection(chatInput, "ltr");
  const inputLanguage = languageForDirection(inputDirection);
  const askLabel = APP_COPY.ask.askLabel;
  const placeholder = APP_COPY.ask.placeholder;
  const sendLabel = APP_COPY.ask.send;

  useLayoutEffect(() => {
    const textarea = inputRef.current;
    if (!textarea) return;

    textarea.style.height = "auto";
    const nextHeight = Math.min(textarea.scrollHeight, 160);
    textarea.style.height = `${nextHeight}px`;
    textarea.style.overflowY = textarea.scrollHeight > 160 ? "auto" : "hidden";
  }, [chatInput, inputRef]);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (canSend) {
      onSend();
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing) return;

    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();

      if (canSend) {
        onSend();
      }
    }
  };

  return (
    <form onSubmit={handleSubmit} className="min-w-0">
      <label
        dir={inputDirection}
        className={cn(
          "grid min-h-14 min-w-0 grid-cols-[minmax(0,1fr)_auto] items-end gap-2 rounded-[14px] p-1.5",
          "border border-[var(--result-border)] bg-[var(--input-background)] shadow-[var(--result-shadow-quiet)]",
          "transition-[border-color,background-color,box-shadow] duration-150",
          "focus-within:border-[var(--result-border-strong)] focus-within:bg-[var(--bg-input)] focus-within:shadow-[var(--shadow-input)]",
        )}
      >
        <span className="sr-only">{askLabel}</span>

        <textarea
          ref={inputRef}
          rows={1}
          value={chatInput}
          onChange={(event) => setChatInput(event.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={placeholder}
          disabled={chatLoading}
          dir={inputDirection}
          lang={inputLanguage}
          aria-label={askLabel}
          className={cn(
            "min-h-11 min-w-0 resize-none bg-transparent px-3 py-2.5 outline-none",
            "text-start font-brand text-[13.5px] font-medium leading-[1.55] text-[var(--result-text)] [unicode-bidi:plaintext]",
            "placeholder:text-[var(--text-disabled)]",
            "disabled:cursor-not-allowed disabled:text-[var(--text-disabled)]",
          )}
        />

        <button
          type="submit"
          disabled={!canSend}
          aria-label={sendLabel}
          aria-busy={chatLoading}
          title={sendLabel}
          className={cn(
            "flex h-11 w-11 shrink-0 items-center justify-center rounded-[12px] border border-transparent",
            "bg-[var(--button-bg)] text-[var(--button-text)] shadow-[0_8px_20px_color-mix(in_srgb,var(--shadow-color)_12%,transparent)]",
            "transition-[background-color,border-color,box-shadow,transform,opacity] duration-150",
            "hover:-translate-y-px hover:bg-[var(--button-bg-hover)] hover:shadow-[0_12px_26px_color-mix(in_srgb,var(--shadow-color)_14%,transparent)] active:translate-y-0",
            "disabled:translate-y-0 disabled:border-[var(--result-border)] disabled:bg-[var(--result-card-bg)] disabled:text-[var(--result-label)] disabled:opacity-70 disabled:shadow-none",
            focusRing,
          )}
        >
          {chatLoading ? <ComposerSpinner /> : <SendIcon />}
        </button>
      </label>
    </form>
  );
}

export default function AskWajeezPanel({
  chatMessages,
  chatInput,
  setChatInput,
  chatLoading,
  suggestedPrompts,
  onSuggestedPrompt,
  onSend,
  chatEndRef,
  inputRef,
}: AskWajeezPanelProps) {
  const COPY = APP_COPY.ask;
  const panelRef = useRef<HTMLElement | null>(null);
  const animatedMessageCountRef = useRef(chatMessages.length);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    const previousCount = animatedMessageCountRef.current;
    animatedMessageCountRef.current = chatMessages.length;

    if (
      !panel ||
      chatMessages.length <= previousCount ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      return;
    }

    const messages = Array.from(
      panel.querySelectorAll<HTMLElement>("[data-gsap-chat-message]"),
    );
    const addedMessages = messages.slice(previousCount);

    const context = gsap.context(() => {
      addedMessages.forEach((message) => {
        const isUser = message.dataset.chatRole === "user";

        gsap.fromTo(
          message,
          { autoAlpha: 0, x: isUser ? 28 : -20, y: isUser ? 0 : 10 },
          {
            autoAlpha: 1,
            clearProps: "opacity,visibility,transform",
            duration: 0.46,
            ease: "power3.out",
            x: 0,
            y: 0,
          },
        );
      });
    }, panel);

    return () => context.revert();
  }, [chatMessages.length]);

  useLayoutEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 144)}px`;
  }, [chatInput, inputRef]);

  const trimmedInput = chatInput.trim();
  const canSend = trimmedInput.length > 0 && !chatLoading;
  const hasMessages = chatMessages.length > 0;

  const visiblePrompts = suggestedPrompts
    .map((prompt) => prompt.trim())
    .filter(
      (prompt, index, list) =>
        prompt.length > 0 && list.indexOf(prompt) === index,
    )
    .slice(0, 3);

  const showPrompts =
    visiblePrompts.length > 0 && !hasMessages && trimmedInput.length === 0;

  return (
    <section ref={panelRef} className="results-chat-panel bg-[var(--result-card-bg)]">
      <header className="grid gap-3 p-5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end sm:px-7 sm:py-5 lg:px-8">
        <div className="min-w-0">


          <h2 className="mt-2 font-brand text-[22px] font-bold leading-[1.1] tracking-[-0.032em] text-[var(--result-text)] sm:text-[24px]">
            {COPY.heading}
          </h2>

          <p className="mt-2 max-w-[680px] font-brand text-[14px] leading-[1.65] text-[var(--result-muted)]">
            {COPY.subtitle}
          </p>
        </div>


      </header>

      {showPrompts ? (
        <SuggestedPrompts
          prompts={visiblePrompts}
          onSuggestedPrompt={onSuggestedPrompt}
        />
      ) : null}

      <div
        data-chat-scroll
        className={cn(
          "bg-[var(--result-card-bg)] px-5 sm:px-7 lg:px-8",
          hasMessages || chatLoading
            ? "max-h-[400px] overflow-y-auto py-4"
            : "py-0",
        )}
      >


        {hasMessages || chatLoading ? (
          <div className="grid gap-3">
            {chatMessages.map((message, index) => (
              <MessageBubble
                key={getMessageKey(message, index)}
                message={message}
                fallbackDirection="ltr"
              />
            ))}

            {chatLoading ? <LoadingBubble /> : null}

            <div ref={chatEndRef} />
          </div>
        ) : (
          <div ref={chatEndRef} />
        )}
      </div>

      <div className="border-t border-[var(--result-border)] bg-[var(--status-neutral-bg)] p-3 sm:p-4 lg:px-8">
        <ChatComposer
          chatInput={chatInput}
          setChatInput={setChatInput}
          chatLoading={chatLoading}
          canSend={canSend}
          inputRef={inputRef}
          onSend={onSend}
        />
      </div>
    </section>
  );
}
