import { LANDING_COPY } from "./landingCopy";

const READING_PATH_CATEGORIES: Record<string, string> = {
  overview: "Overview",
  setup: "Setup",
  entry_point: "Entry point",
  core_flow: "Core flow",
  supporting: "Supporting",
};

export const APP_COPY = {
  nav: {
    brand: "Wajeez",
    create: "Analyze repository",
    saved: "History",
    whyWajeez: "Why Wajeez",
    howItWorks: "How it works",
    account: "Account",
    signIn: "Sign in",
    signingIn: "Signing you in…",
    signInTitle: "Sign in to Wajeez",
    signInSubtitle:
      "Save your analyses and access your history.",
    githubSignIn: "Continue with GitHub",
    signInHelper: "Public repositories only. No setup required.",
    closeSignIn: "Close sign-in",
    signOut: "Sign out",
    primaryNavigation: "Primary navigation",
    developerWorkspace: "Developer workspace",
    completingSignIn: "Completing sign in…",
    returningToWajeez: "You will return to Wajeez automatically.",
  },
  landing: LANDING_COPY,
  analyzeInput: {
    repositoryUrlLabel: "GitHub repository URL",
    fallbackAnalyze: "Analyze repo",
    fallbackAnalyzing: "Analyzing...",
    fallbackClear: "Clear",
    fallbackHelper: "Public repositories only. No setup required.",
  },
  app: {
    suggestedPrompts: [
      "Explain the architecture",
      "What does the README say?",
      "Where is the main entry point?",
      "What are the main dependencies?",
      "What are possible risks?",
    ],
    repoFallback:
      "Repository purpose was not available in the fetched metadata.",
    architectureFallback: "Architecture overview is not available yet.",
    chunksIndexed: "chunks indexed",
    ragFallback: "Not reported for this snapshot",
    savedTitle: "Your repository analyses",
    savedSubtitle:
      "Open previous repository analyses and continue where you left off.",
    savedSignInTitle: "Sign in to view your repository analyses.",
    savedSignInBody: "Sign in to save analyses and reopen them later.",
    savedSignInAction: "Sign in",
    errors: {
      apiBaseMissing: "NEXT_PUBLIC_API_URL is not configured.",
      emptyAnalyze: "Enter a public GitHub repository URL to analyze.",
      invalidGithubUrl: "Enter a valid GitHub repository URL, such as https://github.com/owner/repo.",
      tooManyRequests: "Too many requests. Please wait a moment and try again.",
      usageLimitReached:
        "Usage limit reached. Please wait before trying another analysis.",
      githubRateLimit:
        "GitHub is temporarily limiting repository requests. Please try again later.",
      chatTooLarge: "This repository context is too large for Ask Wajeez.",
      analyzeTooLarge: "This analysis request is too large to process safely.",
      invalidChat:
        "That question or repository context is invalid. Please try again.",
      invalidAnalyze:
        "The repository request is invalid. Check the GitHub URL and try again.",
      authRequired: "Your session expired. Sign in again and retry.",
      repositoryInaccessible:
        "This repository is private or cannot be accessed.",
      repositoryNotFound:
        "Repository not found. Check the owner and repository name.",
      analysisUnavailable:
        "Analysis is temporarily unavailable. Please try again later.",
      chatForbidden: "Ask Wajeez could not access this repository context.",
      chatNotFound:
        "This repository context is no longer available. Run the analysis again.",
      chatUnavailable:
        "Ask Wajeez is temporarily unavailable. Please try again later.",
      chatFallback:
        "Ask Wajeez could not complete the request. Please try again.",
      analyzeFallback:
        "The analysis service could not complete the request. Please try again.",
      chatNetwork:
        "Unable to reach Ask Wajeez. Please check your connection and try again.",
      analyzeNetwork:
        "Unable to reach the analysis service. Please check your connection and try again.",
      analyzeTimeout:
        "Request timed out after 120 seconds. The repository might be too large.",
      analysisCancelled: "Analysis cancelled.",
      noAnswer: "No answer returned.",
      genericChat: "Sorry, something went wrong. Please try again.",
      chatTimeout: "Ask request timed out after 60 seconds.",
    authCallback: "Sign in could not be completed. Please try again.",
    authCancelled: "Sign in was cancelled. You can try again whenever you're ready.",
      authProviderDisabled:
        "GitHub sign in is not available right now. Please try again later.",
      authServiceUnavailable:
        "Sign in is temporarily unavailable. Please try again later.",
      savedBriefIncomplete:
        "This saved brief is incomplete. Please rerun the analysis to save it again.",
      savedBriefLoadFailed: "Failed to load saved analysis",
    },
  },
  dashboard: {
    title: "Saved analyses",
    subtitle: "Reopen saved repository briefs and return to the context you need.",
    eyebrow: "History",
    countLabel: "saved",
    refresh: "Refresh",
    refreshing: "Refreshing...",
    newAnalysis: "Analyze repository",
    emptyTitle: "No saved analyses yet",
    emptyHint:
      "Analyze a public GitHub repository and Wajeez will keep the brief here for later.",
    emptyAction: "Analyze repository",
    open: "Open brief",
    openingHint: "Open saved brief",
    staleErrorTitle: "Saved analyses could not refresh",
    staleErrorHint: "You can keep using the briefs already shown here.",
    analyzed: "Analyzed",
    analyzedLabel: "ANALYZED",
    unknownDate: "Date not available",
    stars: "stars",
    forks: "forks",
    descriptionFallback:
      "No repository description was saved for this analysis.",
    loading: "Loading saved analyses...",
    errorTitle: "Couldn't load saved analyses",
    errorMessage:
      "Something went wrong while fetching your repository library. Try refreshing the page.",
    savedRepoAnalysesLabel: "Saved repository analyses",
    repositoryColumn: "Repository",
    actionColumn: "Action",
  },
  resultsPage: {
    repositoryBriefLabel: "Repository brief",
    analysisCoverageLabel: "Analysis coverage",
    analysisCoverageTitle: "Analysis coverage",
    repositoryAnalysisLabel: "Repository analysis",
    askWajeezLabel: "Ask Wajeez",
    onThisPage: "On this page",
    sections: {
      overview: "Overview",
      importantFiles: "Important Files",
      startHere: "Start Here",
      architecture: "Architecture",
      techStack: "Tech Stack",
      askWajeez: "Ask Wajeez",
    },
  },
  resultsHeader: {
    eyebrow: "Repository brief",
    fallbackDescription: "Repository analysis is ready.",
    newAnalysis: "New analysis",
    github: "GitHub",
    controlsLabel: "Repository controls",
    githubLabel: "View repository on GitHub",
    metadata: {
      stars: "stars",
      forks: "forks",
      branch: "branch",
      language: "language",
      updated: "updated",
    },
  },
  saveStatus: {
    saving: "Saving",
    saved: "Saved",
    failed: "Save failed",
    guest: "Guest mode",
    failedTitle: "Save failed. Check console for details.",
    guestTitle: "Guest mode - this brief is not saved.",
  },
  analysisOverview: {
    eyebrow: "Project brief",
    heading: "What this repository does",
    empty: "No focused project brief is available for this repository.",
    sourceLabel: "Sources",
    moreSources: "more",
    legacyProjectTypePrefix: "This repository is categorized as",
    legacyCategorizedPrefix: "The repository appears to be",
    legacyStartTracingPrefix: "Start by tracing",
    legacyAudienceFallback:
      "The saved analysis does not identify a specific audience.",
    legacyStartHereFallback:
      "Use the focused reading path as the first pass through the repository.",
    fields: {
      summary: "Summary",
      whyItExists: "Why it exists",
      howItWorks: "How it works",
      whatMattersMost: "What matters most",
    },
  },
  readingPath: {
    eyebrow: "Start here",
    heading: "Files to open first",
    subtitle:
      "A focused reading path through the files that explain the repository fastest.",
    reason: "Why this file",
    notice: "What to notice",
    empty: "No reading path was generated for this repository.",
    fileCount: "files",
    fallbackReason:
      "Open this file to build context before moving deeper into the repository.",
    fallbackNotice:
      "Look for the entry points, setup assumptions, and core flow this file exposes.",
    categories: READING_PATH_CATEGORIES,
  },
  importantFiles: {
    eyebrow: "Key implementation files",
    heading: "Important Files",
    subtitle:
      "Files that explain the main parts of this project.",
    empty:
      "No key implementation files were identified in this analysis.",
    more: "more files in the analysis",
    fileCount: "files",
    states: {
      strong: "Strong evidence",
      partial: "Partial evidence",
      read: "Read during analysis",
      signal: "Repository signal",
    },
  },
  architecture: {
    eyebrow: "Architecture map",
    heading: "How the repository fits together",
    subtitle: "A focused view of the main parts and the paths between them.",
    empty: "No focused architecture map is available for this repository.",
    entry: "Entry",
    unknown: "Part",
    from: "From",
    componentSingular: "component",
    componentPlural: "components",
    connectionSingular: "connection",
    connectionPlural: "connections",
    connectsTo: "connects to",
    relationshipsLabel: "Architecture relationships",
    types: {
      ui: "UI",
      api: "API",
      service: "Core",
      database: "Database",
      external_api: "External API",
      llm: "LLM",
      auth: "Auth",
      storage: "Storage",
      tooling: "Tooling",
      unknown: "Part",
    },
  },
  ask: {
    eyebrow: "Repository Q&A",
    heading: "Ask Wajeez",
    subtitle:
      "Use the repository context to ask about files, architecture, setup, or how parts connect.",
    grounded: "Repo-aware answers",
    prompts: "Suggested questions",
    askLabel: "Ask about this repository",
    placeholder: "Ask about this repository...",
    emptyTitle: "Start with a focused question",
    empty:
      "Choose one of the suggested questions above, or ask about any file, folder, or concept in this repository.",
    send: "Send",
    thinking: "Wajeez is reading the repository context...",
    user: "You",
    assistant: "Wajeez",
  },
  sourceList: {
    sources: "Sources",
    more: "more sources",
  },
  techStack: {
    eyebrow: "Technical foundation",
    heading: "Tech Stack",
    subtitle:
      "Technologies and dependencies grouped by how this project uses them.",
    empty:
      "No technologies were identified in this analysis.",
    columns: {
      category: "Category",
      technology: "Technology",
      evidence: "Usage",
    },
    categories: {
      frontend: "Frontend",
      backend: "Backend",
      languages: "Languages",
      database: "Database",
      ai: "AI",
      infrastructure: "Infrastructure",
      testing: "Testing",
      build_tools: "Build tools",
      tools: "Tools",
      developer_tools: "Developer tools",
      additional: "Additional signals",
    },
    states: {
      confirmed_implementation: "Used in implementation",
      confirmed_manifest_config: "Configured",
      dependency_only: "Declared dependency",
      unconfirmed: "Use not established",
    },
  },
};

export type AppCopy = typeof APP_COPY;

export type AnalysisOverviewCopy = AppCopy["analysisOverview"];
export type ReadingPathCopy = AppCopy["readingPath"];
