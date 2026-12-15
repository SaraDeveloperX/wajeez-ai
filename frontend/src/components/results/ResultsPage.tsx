"use client";

import { useEffect, useLayoutEffect, useRef, useState, Activity, type RefObject } from "react";
import { gsap } from "gsap";
import { APP_COPY } from "@/lib/copy";
import type { AnalyzeResult, ChatMessage, SaveStatus } from "@/types/wajeez";
import AnalysisOverview from "./AnalysisOverview";
import ArchitectureMapSection from "./ArchitectureMapSection";
import AskWajeezPanel from "./AskWajeezPanel";
import ImportantFilesSection from "./ImportantFilesSection";
import ReadingPathSection from "./ReadingPathSection";
import ResultsHeader from "./ResultsHeader";
import TechStackSection from "./TechStackSection";
import "./results.css";

const exploreTabs = [
  { id: "start-here", label: "Start Here" },
  { id: "important-files", label: "Important Files" },
  { id: "architecture", label: "Project Map" },
  { id: "tech-stack", label: "Tech Stack" },
] as const;
type ExploreTab = typeof exploreTabs[number]["id"];

interface ResultsPageProps {
  result: AnalyzeResult;
  repoDescription: string;
  architectureSummary: string;
  saveStatus: SaveStatus;
  chatMessages: ChatMessage[];
  chatInput: string;
  setChatInput: (value: string) => void;
  chatLoading: boolean;
  askPanelRef: RefObject<HTMLElement | null>;
  chatEndRef: RefObject<HTMLDivElement | null>;
  chatInputRef: RefObject<HTMLTextAreaElement | null>;
  formatNumber: (value: number) => string;
  onClear: () => void;
  onSuggestedPrompt: (prompt: string) => void;
  onSendChatMessage: () => void;
}


export default function ResultsPage({
  result,
  repoDescription,
  architectureSummary,
  saveStatus,
  chatMessages,
  chatInput,
  setChatInput,
  chatLoading,
  askPanelRef,
  chatEndRef,
  chatInputRef,
  formatNumber,
  onClear,
  onSuggestedPrompt,
  onSendChatMessage,
}: ResultsPageProps) {
  const copy = APP_COPY.resultsPage;
  const [activeTab, setActiveTab] = useState<ExploreTab>("start-here");
  const tabsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const tabs = tabsRef.current;
    const selected = tabs?.querySelector<HTMLElement>(`#tab-${activeTab}`);
    if (!tabs || !selected) return;
    const tabBounds = selected.getBoundingClientRect();
    const listBounds = tabs.getBoundingClientRect();
    if (tabBounds.left < listBounds.left) tabs.scrollLeft -= listBounds.left - tabBounds.left;
    if (tabBounds.right > listBounds.right) tabs.scrollLeft += tabBounds.right - listBounds.right;
  }, [activeTab]);
  const rootRef = useRef<HTMLElement | null>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const [askPassed, setAskPassed] = useState(false);
  const [askHeight, setAskHeight] = useState<number>();
  const askSlotRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const slot = askSlotRef.current;
    if (!slot) return;
    const observer = new IntersectionObserver(([entry]) => {
      setAskPassed(!entry.isIntersecting && entry.boundingClientRect.bottom <= 80);
    }, { rootMargin: "-80px 0px 0px 0px" });
    observer.observe(slot);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!chatOpen) return;
    const dialog = dialogRef.current;
    const trigger = triggerRef.current;
    dialog?.showModal();
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      dialog?.close();
      document.body.style.overflow = overflow;
      trigger?.focus({ preventScroll: true });
    };
  }, [chatOpen]);

  useLayoutEffect(() => {
    const root = rootRef.current;

    if (
      !root ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      return;
    }

    const groups = Array.from(
      root.querySelectorAll<HTMLElement>("[data-gsap-results-group]"),
    );

    const context = gsap.context(() => {
      gsap.fromTo(
        groups,
        { autoAlpha: 0, y: 12 },
        {
          autoAlpha: 1,
          clearProps: "opacity,visibility,transform",
          duration: 0.74,
          ease: "power3.out",
          stagger: 0.1,
          y: 0,
        },
      );
    }, root);

    return () => context.revert();
  }, []);

  const focusedSuggestedPrompts =
    (result.professional_analysis?.suggested_questions.map((item) => item.question) ??
      result.ask_wajeez?.suggested_questions)
      ?.map((prompt) => prompt.trim())
      .filter((prompt) => prompt.length > 0) ?? [];

  const evidencePath = result.professional_analysis?.reading_plan?.[0]?.path
    ?? result.start_here?.[0]?.path ?? result.structure?.entry_points?.[0];
  const fileName = evidencePath?.replaceAll("\\", "/").split("/").pop();
  const specificPrompts = focusedSuggestedPrompts.filter((prompt) =>
    !/^(how is this project structured|what are the important parts|where should i start reading)\??$/i.test(prompt));
  const componentPrompts = (result.professional_analysis?.architecture_graph.nodes ?? [])
    .filter((node) => node.type !== "external_caller" && node.label.trim().length > 2)
    .map((node) => `How does ${node.label} work?`);
  const askSuggestedPrompts = [...new Set([
    ...specificPrompts,
    ...componentPrompts,
    ...(fileName && fileName.length <= 48 ? [`What does ${fileName} do?`] : []),
  ])].slice(0, 3);
  if (askSuggestedPrompts.length === 0) {
    askSuggestedPrompts.push(
      "What does this repository do?",
      "Where should I start reading?",
      "Which parts work together?",
    );
  }

  const askPanel = (
    <section ref={askPanelRef} id="ask-wajeez" className="results-ask" aria-label={copy.askWajeezLabel}>
      <AskWajeezPanel chatMessages={chatMessages} chatInput={chatInput}
        setChatInput={setChatInput} chatLoading={chatLoading} suggestedPrompts={askSuggestedPrompts}
        onSuggestedPrompt={onSuggestedPrompt} onSend={onSendChatMessage}
        chatEndRef={chatEndRef} inputRef={chatInputRef} />
    </section>
  );


  return (
    <section
      ref={rootRef}
      id="repository-brief"
      aria-label={copy.repositoryBriefLabel}
      data-wajeez-results="true"
      className="relative min-h-[calc(100svh-var(--navbar-height))] w-full overflow-hidden bg-[var(--result-page-bg)] text-[var(--result-muted)]"
    >
      <div className="mx-auto w-full max-w-[1240px] px-4 pb-16 pt-6 sm:px-6 sm:pb-20 sm:pt-8 lg:px-8 lg:pb-24 lg:pt-9 xl:px-5">
        <div className="min-w-0">

          <div className="min-w-0 space-y-4 sm:space-y-5">
            <div data-gsap-results-group="header">
              <ResultsHeader
                result={result}
                repoDescription={repoDescription}
                saveStatus={saveStatus}
                coverageNotes={[]}
                formatNumber={formatNumber}
                onClear={onClear}
              />
            </div>

            <main aria-label={copy.repositoryAnalysisLabel} className="min-w-0">
              <div className="results-content">
                <div className="results-intro">
                <div
                  id="overview"
                  className="scroll-mt-[calc(var(--navbar-height)+24px)]"
                  data-gsap-results-group="summary"
                >
                  <AnalysisOverview
                    result={result}
                    repoDescription={repoDescription}
                    architectureSummary={architectureSummary}
                  />
                  <div className="results-analysis-notes">
                    {(result.coverage_notes ?? []).length > 0 ? (
                      <details><summary>Analysis coverage</summary>
                        {result.coverage_notes?.map((note, index) => <p key={index}>{note}</p>)}
                      </details>
                    ) : null}
                  </div>
                </div>

                <div ref={askSlotRef} className="results-ask-slot" style={chatOpen ? { minHeight: askHeight } : undefined}>
                  {!chatOpen ? askPanel : null}
                </div>
                </div>
                <button type="button" className="results-mobile-ask" onClick={() => setChatOpen(true)}>Ask Wajeez</button>
                <section id="explore" className="results-explore scroll-mt-[calc(var(--navbar-height)+24px)]" aria-labelledby="explore-heading">
                  <header className="results-explore-heading">
                    <h2 id="explore-heading">Explore the repository</h2>
                    <div ref={tabsRef} role="tablist" aria-label="Explore repository" className="results-tabs">
                      {exploreTabs.map((tab, index) => (
                        <button key={tab.id} type="button" role="tab" id={`tab-${tab.id}`}
                          aria-controls={tab.id} aria-selected={activeTab === tab.id}
                          tabIndex={activeTab === tab.id ? 0 : -1}
                          onClick={() => setActiveTab(tab.id)}
                          onKeyDown={(event) => {
                            const next = event.key === "ArrowRight" ? (index + 1) % exploreTabs.length
                              : event.key === "ArrowLeft" ? (index + exploreTabs.length - 1) % exploreTabs.length
                              : event.key === "Home" ? 0 : event.key === "End" ? exploreTabs.length - 1 : null;
                            if (next === null) return;
                            event.preventDefault();
                            setActiveTab(exploreTabs[next].id);
                            document.getElementById(`tab-${exploreTabs[next].id}`)?.focus();
                          }}>{tab.label}</button>
                      ))}
                    </div>
                  </header>
                <div className="results-reading-files">
                  <div
                    id="start-here"
                    role="tabpanel" aria-labelledby="tab-start-here" tabIndex={0}
                    hidden={activeTab !== "start-here"}
                    className="scroll-mt-[calc(var(--navbar-height)+24px)] border-t border-[var(--result-border)] p-3 sm:p-4 xl:border-s xl:border-t-0"
                    data-gsap-results-group="start-here"
                  >
                    <ReadingPathSection
                      readingPlan={result.professional_analysis?.reading_plan}
                      startHere={result.start_here}
                      steps={result.reading_path ?? []}
                    />
                  </div>
                  <div
                    id="important-files"
                    role="tabpanel" aria-labelledby="tab-important-files" tabIndex={0}
                    hidden={activeTab !== "important-files"}
                    className="scroll-mt-[calc(var(--navbar-height)+24px)]"
                    data-gsap-results-group="important-files"
                  >
                    <ImportantFilesSection result={result} />
                  </div>
                </div>
                <div
                  id="architecture"
                    role="tabpanel" aria-labelledby="tab-architecture" tabIndex={0}
                    hidden={activeTab !== "architecture"}
                  className="scroll-mt-[calc(var(--navbar-height)+24px)] border-t border-[var(--result-border)]"
                  data-gsap-results-group="architecture"
                >
                  <Activity mode={activeTab === "architecture" ? "visible" : "hidden"}>
                  <ArchitectureMapSection
                    architectureMap={result.architecture_map}
                    professionalAnalysis={result.professional_analysis}
                  />
                  </Activity>
                </div>

                <div
                  id="tech-stack"
                    role="tabpanel" aria-labelledby="tab-tech-stack" tabIndex={0}
                    hidden={activeTab !== "tech-stack"}
                  className="scroll-mt-[calc(var(--navbar-height)+24px)] border-t border-[var(--result-border)]"
                  data-gsap-results-group="tech-stack"
                >
                  <TechStackSection
                    technologyRoles={result.professional_analysis?.technology_roles}
                    techStack={result.tech_stack ?? result.appendix?.tech_stack ?? null}
                  />
                </div>

                </section>
              </div>
            </main>
          </div>
        </div>
      </div>
      <button ref={triggerRef} type="button" className="results-ask-trigger"
        aria-label="Ask Wajeez" data-visible={askPassed} aria-haspopup="dialog" aria-expanded={chatOpen}
        onClick={() => { setAskHeight(askSlotRef.current?.offsetHeight); setChatOpen(true); }}>
        <span className="results-ask-trigger-label">Ask Wajeez</span>
        <svg aria-hidden="true" width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M20 11.5a8 8 0 0 1-8 8H5l-3 2v-10a9 9 0 0 1 18 0Z" /><path d="M7 9h8M7 13h5" /></svg>
      </button>
      {chatOpen ? <dialog ref={dialogRef} className="results-chat-dialog" aria-label="Ask Wajeez"
        onCancel={(event) => { event.preventDefault(); setChatOpen(false); }}
        onClick={(event) => { if (event.target === event.currentTarget) setChatOpen(false); }}>
        <div className="results-chat-sheet">
          <button type="button" className="results-chat-close" aria-label="Close Ask Wajeez" onClick={() => setChatOpen(false)}>Close ×</button>
          {askPanel}
        </div>
      </dialog> : null}
    </section>
  );
}
