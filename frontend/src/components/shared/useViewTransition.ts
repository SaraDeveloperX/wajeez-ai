"use client";

import { useCallback, useLayoutEffect, useRef, type Dispatch, type RefObject, type SetStateAction } from "react";
import { flushSync } from "react-dom";
import { gsap } from "gsap";

interface ViewTransitionOptions { scrollToTop?: boolean; }
interface ViewTransitionResult<View extends string> {
  viewRef: RefObject<HTMLDivElement | null>;
  transitionTo: (nextView: View, options?: ViewTransitionOptions) => void;
}

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const clearViewStyles = (view: HTMLDivElement | null) => {
  if (view) gsap.set(view, { clearProps: "opacity,visibility,transform,pointerEvents" });
};

export function useViewTransition<View extends string>(
  currentView: View,
  setCurrentView: Dispatch<SetStateAction<View>>,
): ViewTransitionResult<View> {
  const viewRef = useRef<HTMLDivElement | null>(null);
  const contextRef = useRef<gsap.Context | null>(null);
  const timelineRef = useRef<gsap.core.Timeline | null>(null);
  const previousViewRef = useRef(currentView);
  const pendingViewRef = useRef<View | null>(null);
  const scrollOnSwapRef = useRef(false);

  const stopTransition = useCallback(() => {
    timelineRef.current?.kill();
    timelineRef.current = null;
    contextRef.current?.revert();
    contextRef.current = null;
    clearViewStyles(viewRef.current);
  }, []);

  useLayoutEffect(() => {
    const view = viewRef.current;
    if (!view || previousViewRef.current === currentView) {
      clearViewStyles(view);
      return;
    }
    previousViewRef.current = currentView;

    if (scrollOnSwapRef.current) {
      window.scrollTo({ top: 0, behavior: "auto" });
      scrollOnSwapRef.current = false;
    }
    if (reducedMotion()) {
      clearViewStyles(view);
      return;
    }

    stopTransition();
    contextRef.current = gsap.context(() => {
      timelineRef.current = gsap.timeline({
        onComplete: () => { clearViewStyles(view); timelineRef.current = null; },
        onInterrupt: () => clearViewStyles(view),
      });
      timelineRef.current.fromTo(
        view,
        { autoAlpha: 0, y: 32 },
        { autoAlpha: 1, clearProps: "opacity,visibility,transform", duration: 0.62, ease: "power3.out", y: 0 },
      );
    }, view);
    return stopTransition;
  }, [currentView, stopTransition]);

  useLayoutEffect(() => stopTransition, [stopTransition]);

  const transitionTo = useCallback((nextView: View, options: ViewTransitionOptions = {}) => {
    if (nextView === currentView) {
      if (options.scrollToTop) window.scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" });
      return;
    }

    const view = viewRef.current;
    pendingViewRef.current = nextView;
    scrollOnSwapRef.current = Boolean(options.scrollToTop);
    stopTransition();

    if (!view || reducedMotion()) {
      const pending = pendingViewRef.current;
      pendingViewRef.current = null;
      if (pending) setCurrentView(pending);
      return;
    }

    contextRef.current = gsap.context(() => {
      timelineRef.current = gsap.timeline({
        onComplete: () => {
          const pending = pendingViewRef.current;
          timelineRef.current = null;
          if (pending) {
            pendingViewRef.current = null;
            flushSync(() => setCurrentView(pending));
          }
        },
        onInterrupt: () => clearViewStyles(view),
      });
      timelineRef.current.to(view, {
        autoAlpha: 0, duration: 0.28, ease: "power3.inOut", pointerEvents: "none", y: -16,
      });
    }, view);
  }, [currentView, setCurrentView, stopTransition]);

  return { viewRef, transitionTo };
}
