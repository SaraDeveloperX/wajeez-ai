export interface LandingCard {
  title: string;
  desc: string;
}

export interface LandingExample {
  label: string;
  url: string;
}

export interface LandingCopy {
  heroEyebrow: string;
  heroHeadline: string;
  heroHeadlineMobileLines: readonly string[];
  heroHeadlineDesktopLines: readonly string[];
  heroSubtitle: string;
  heroExamplesLabel: string;
  heroExamples: readonly LandingExample[];
  repoPlaceholder: string;
  analyzeButton: string;
  analyzing: string;
  heroPlaceholder: string;
  heroButton: string;
  heroLoading: string;
  heroClear: string;
  inputHelper: string;
  heroReassurance: string;
  whyEyebrow: string;
  whyTitle: string;
  whyIntro: string;
  whyItems: readonly LandingCard[];
  howEyebrow: string;
  howItWorksTitle: string;
  howItWorksIntro: string;
  stepLabel: string;
  steps: readonly LandingCard[];
  footerTitle: string;
  footerDesc: string;
  footerLinksLabel: string;
  footerWhyWajeez: string;
  footerHowItWorks: string;
  footerCopy: string;
}

export interface LandingSectionProps {
  localCopy: LandingCopy;
}

export const LANDING_COPY: LandingCopy = {
  heroEyebrow: "GitHub repository analysis",

  heroHeadline:
    "Understand a GitHub repository and ask about the code",

  heroHeadlineMobileLines: [
    "Understand a GitHub",
    "repository and ask",
    "about the code",
  ],

  heroHeadlineDesktopLines: [
    "Understand a GitHub repository",
    "and ask about the code",
  ],

  heroSubtitle:
    "Wajeez analyzes a repository to explain what the project does, show its structure and important files, and answer questions using evidence from the code.",

  heroExamplesLabel: "Try an example",

  heroExamples: [
    {
      label: "LangGraph",
      url: "https://github.com/langchain-ai/langgraph",
    },
    {
      label: "LlamaIndex",
      url: "https://github.com/run-llama/llama_index",
    },
    {
      label: "vLLM",
      url: "https://github.com/vllm-project/vllm",
    },
  ],

  repoPlaceholder: "https://github.com/owner/repo",

  analyzeButton: "Analyze repository",

  analyzing: "Analyzing...",

  heroPlaceholder: "https://github.com/owner/repo",

  heroButton: "Analyze repository",

  heroLoading: "Analyzing...",

  heroClear: "Clear",

  inputHelper:
    "Public repositories only. No account needed to analyze.",

  heroReassurance:
    "Public repositories only. No account needed to analyze.",

  whyEyebrow: "WHY WAJEEZ",

  whyTitle:
    "A clear view of the repository",

  whyIntro:
    "See what the project does, how it is structured, which files matter, and what you can ask about.",

  whyItems: [
    {
      title: "Repository overview",
      desc:
        "See what the project does, its main parts, and what matters.",
    },
    {
      title: "Project structure",
      desc:
        "See how the main parts of the project are organized and connected.",
    },
    {
      title: "Important files",
      desc:
        "Find the files that play an important role and understand why they matter.",
    },
    {
      title: "Ask Wajeez",
      desc:
        "Ask questions about the repository and get answers grounded in the code, with source references when available.",
    },
  ],

  howEyebrow: "How it works",

  howItWorksTitle:
    "How Wajeez works",

  howItWorksIntro:
    "Analyze the repository, review the results, then ask about the code.",

  stepLabel: "Step",

  steps: [
    {
      title: "Add a repository",
      desc:
        "Paste a public GitHub repository link.",
    },
    {
      title: "Review the analysis",
      desc:
        "See the project overview, structure, important files, and suggested starting points.",
    },
    {
      title: "Ask about the code",
      desc:
        "Ask focused questions and follow the files and code behind the answer.",
    },
  ],

  footerTitle: "Wajeez",

  footerDesc:
    "Understand the repository, explore its structure and important files, and ask questions grounded in the code.",

  footerLinksLabel: "Footer links",

  footerWhyWajeez: "Why Wajeez",

  footerHowItWorks: "How it works",

  footerCopy:
    "© 2026 Wajeez. All rights reserved.",
};