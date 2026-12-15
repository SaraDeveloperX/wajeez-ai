"use client";

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type RefObject } from "react";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  EdgeLabelRenderer,
  Controls,
  ControlButton,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  getViewportForBounds,
  useReactFlow,
  useStore,
} from "@xyflow/react";
import type { Edge, EdgeProps, Node, NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { APP_COPY } from "@/lib/copy";
import type {
  ArchitectureMap,
  ProfessionalAnalysis,
  ProfessionalArchitectureGraphEdge,
  ProfessionalEvidenceReference,
} from "@/types/wajeez";
import { createProjectMapLayout, groupRelationships, NODE_WIDTH, NODE_HEIGHT, type MapPort, type MapRect, type Point } from "./projectMapLayout";

interface ArchitectureMapSectionProps {
  architectureMap?: ArchitectureMap | null;
  professionalAnalysis?: ProfessionalAnalysis | null;
}

type Selection = { kind: "node" | "edge" | "group"; id: string } | null;
type ProfessionalNodeData = {
  label: string;
  type: string;
  group?: string;
  responsibility: string;
  muted: boolean;
  highlighted: boolean;
  ports: MapPort[];
};
type ProfessionalFlowNode = Node<ProfessionalNodeData, "professionalNode">;

function roleLabel(type: string) {
  const libraryRoles: Record<string, string> = { library_builder: "Authoring API", library_executable: "Execution", state_subsystem: "State / data", runtime_context: "Runtime context", persistence: "Optional persistence", external_caller: "Library consumer" };
  if (libraryRoles[type]) return libraryRoles[type];
  if (type === "runtime_deployable") return "Application";
  if (type === "ui_page") return "UI / Interface";
  if (/cli|entry/.test(type)) return "Entry / Interface";
  return { api: "API / Server", logic: "Service / Logic", data: "Data / Database", auth: "Auth / Security", support: "External / Configuration" }[nodeTone(type)];
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

function humanize(value: string) {
  return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function shortPath(path: string) {
  const parts = path.replaceAll("\\", "/").split("/").filter(Boolean);
  return parts.length <= 3 ? parts.join("/") : `.../${parts.slice(-3).join("/")}`;
}

function confidenceLabel(value: "high" | "medium" | "low") {
  if (value === "high") return "High confidence";
  if (value === "medium") return "Partial evidence";
  return "Limited coverage";
}

function shortFlowLabel(name: string) {
  const normalized = name.toLowerCase();
  if (normalized.includes("server") && normalized.includes("plugin")) return "CLI → Server → Plugins";
  if (normalized.includes("cli") && normalized.includes("build")) return "CLI → Build";
  if (normalized.includes("transform")) return "Transform pipeline";
  if (normalized.includes("stripe")) return "Stripe checkout";
  if (normalized.includes("authenticated request")) return "Authenticated request";
  if (normalized.includes("persistence-backed")) return "Request → Data";
  if (normalized.includes("item") && normalized.includes("persistence")) return "Items → Database";
  if (normalized.includes("user") && normalized.includes("service")) return "Users → Service";
  if (normalized.includes("public request") && normalized.includes("session")) return "API → Session";
  if (normalized.includes("adapter") && normalized.includes("transport")) return "Adapter → Transport";
  if (normalized.includes("decorator") && normalized.includes("terminal")) return "Decorator → Output";
  if (normalized.includes("option parsing")) return "Option parsing";
  if (normalized.includes("prompt") && normalized.includes("conversion")) return "Prompt → Type conversion";
  return name.length > 34 ? `${name.slice(0, 31).trimEnd()}…` : name;
}

function shortRelationship(relationship: string) {
  const labels: Record<string, string> = {
    routes_to: "routes to",
    invokes: "calls",
    delegates_to: "calls",
    renders: "renders",
    reads_from: "reads",
    writes_to: "writes",
    queries: "queries",
    authenticates_with: "authenticates",
    authorizes: "authorizes",
    loads_config_from: "reads config",
    reads_env: "reads config",
    sends_request_to: "sends request",
    publishes: "publishes",
    consumes: "consumes",
    transforms: "transforms",
    returns: "returns",
  };
  return labels[relationship] ?? relationship.replaceAll("_", " ");
}

function EvidenceList({ evidence }: { evidence: ProfessionalEvidenceReference[] }) {
  if (evidence.length === 0) return null;
  return (
    <ul className="mt-2.5 grid list-none gap-1.5 p-0">
      {evidence.map((item, index) => (
        <li key={`${item.path}-${item.line ?? 0}-${index}`} className="min-w-0 font-brand text-[11px] leading-[1.5] text-[var(--result-muted)]">
          <code dir="ltr" title={item.path} className="font-mono text-[10.5px] font-semibold text-[var(--result-text)] [overflow-wrap:anywhere]">
            {item.path}{item.line ? `:${item.line}` : ""}
          </code>
          {item.symbol ? <span> · {item.symbol}</span> : null}
          {item.relationship ? <span> · {shortRelationship(item.relationship)}</span> : null}
        </li>
      ))}
    </ul>
  );
}

function nodeTone(type: string) {
  const role = type.toLowerCase();
  if (role === "library_builder") return "api";
  if (role === "state_subsystem") return "data";
  if (/auth|security|permission|credential/.test(role)) return "auth";
  if (/external|integration|config|infra/.test(role)) return "support";
  if (/database|storage|data|model|persist/.test(role)) return "data";
  if (/entry|route|interface|cli|api|server/.test(role)) return "api";
  return "logic";
}

function ProfessionalNodeCard({ data, selected }: NodeProps<ProfessionalFlowNode>) {
  const zoom = useStore((state) => Math.round(state.transform[2] * 50) / 50);
  const overview = zoom < 0.55;
  return (
    <article
      data-node-overview={overview}
      style={{ "--overview-title-size": `${Math.min(36, Math.max(15, 9 / Math.max(zoom, 0.1)))}px` } as CSSProperties}
      data-node-tone={nodeTone(data.type)}
      data-node-active={data.highlighted}
      data-node-muted={data.muted}
      data-node-selected={selected}
      className={cn(
        "h-[116px] w-[206px] rounded-[18px] border bg-[var(--result-card-bg)] px-4 py-3.5 transition-[opacity,border-color,box-shadow]",
        selected || data.highlighted
          ? "border-[var(--result-border-strong)] shadow-[var(--result-shadow-quiet)]"
          : "border-[var(--result-border)]",
      )}
    >
      <svg className="results-map-node-surface" viewBox="0 0 206 116" aria-hidden="true">
        <path d="M0 58 C0 18 5 3 25 2 C72 0 146 1 181 3 C201 4 206 18 206 58 C206 99 200 112 180 114 C130 116 73 115 26 114 C5 113 0 99 0 58Z" />
      </svg>
      {data.ports.map(port => <Handle key={port.id} id={port.id} type={port.kind}
        position={port.side === "left" ? Position.Left : Position.Right}
        style={{ top: port.offset, [port.side]: 0 }}
        className="!h-1.5 !w-1.5 !border-0 !bg-[var(--diagram-handle-bg)]" />)}
      <h3 title={data.label} className="line-clamp-2 font-brand text-[15px] font-semibold leading-[1.25] text-[var(--result-text)]">
        {data.label}
      </h3>
      <p className="results-map-role truncate">
        {roleLabel(data.type)}
      </p>
      <p className="results-map-node-description mt-1.5 truncate font-brand text-[12px] leading-[1.42] text-[var(--result-muted)]">{data.responsibility}</p>
    </article>
  );
}

function MapHeading({ data }: NodeProps<Node<{ label: string }>>) {
  return <div className="results-map-column-heading" style={{ width: NODE_WIDTH, height: 22 }}>{data.label}</div>;
}
const nodeTypes = { professionalNode: ProfessionalNodeCard, mapHeading: MapHeading };

type OverviewEdgeData = {
  points: Point[];
  badge: MapRect | null;
  relationshipIds: string[];
  description: string;
  onSelect?: () => void;
  onHover?: (hovered: boolean) => void;
};

function ArchitectureEdge(props: EdgeProps<Edge<OverviewEdgeData>>) {
  const points = props.data?.points ?? [];
  if (points.length < 2) return null;
  const path = points.map((point, index) => `${index ? "L" : "M"} ${point.x} ${point.y}`).join(" ");
  const badge = props.data?.badge;
  return <>
    {/* A background gap at perpendicular crossings distinguishes them from junctions. */}
    <path d={path} fill="none" stroke="var(--result-card-bg)" strokeWidth={7} style={{ pointerEvents: "none" }} />
    <BaseEdge id={props.id} path={path} markerEnd={props.markerEnd} style={props.style} interactionWidth={20} />
    {badge ? <EdgeLabelRenderer>
      <button type="button" className="nodrag nopan absolute flex items-center justify-center rounded-full border border-[var(--result-border-strong)] bg-[var(--result-card-bg)] font-brand text-[12px] font-bold text-[var(--result-text)] shadow-sm focus-visible:outline-2 focus-visible:outline-blue-600"
        aria-label={props.data?.description} aria-pressed={props.selected}
        onClick={props.data?.onSelect} onMouseEnter={() => props.data?.onHover?.(true)} onMouseLeave={() => props.data?.onHover?.(false)}
        style={{ zIndex: 30, pointerEvents: "all", width: badge.width, height: badge.height, transform: `translate(${badge.x}px,${badge.y}px)`, borderColor: props.selected ? "#2563EB" : undefined }}>
        {props.data?.relationshipIds.length}
      </button>
    </EdgeLabelRenderer> : null}
  </>;
}
const edgeTypes = { architecture: ArchitectureEdge };

function buildProfessionalGraph(professional: ProfessionalAnalysis, selectedFlowId: string | null, selection: Selection, hoveredEdge: string | null, mobile = false, layout = createProjectMapLayout(professional.architecture_graph, mobile)) {
  const graph = professional.architecture_graph;
  const selectedFlow = graph.principal_flows.find((flow) => flow.id === selectedFlowId);
  const flowNodeIds = new Set(selectedFlow?.node_ids ?? []);
  const flowEdgeIds = new Set(selectedFlow?.edge_ids ?? []);
  // Emphasize actual verified links between successive steps even when the
  // flow's edge-id list is incomplete. Never synthesize a relationship.
  for (let index = 0; index < (selectedFlow?.node_ids.length ?? 0) - 1; index++) {
    const source = selectedFlow!.node_ids[index], target = selectedFlow!.node_ids[index + 1];
    for (const edge of graph.edges) {
      if ((edge.source === source && edge.target === target) || (edge.source === target && edge.target === source)) flowEdgeIds.add(edge.id);
    }
  }
  const groupLabels = new Map(graph.groups.map((group) => [group.id, group.label]));
  const { positions, ports } = layout;
  const headings: Node[] = layout.headings.map(heading => ({
    id: heading.id, type: "mapHeading", position: { x: heading.rect.x, y: heading.rect.y },
    initialWidth: heading.rect.width, initialHeight: heading.rect.height, data: { label: heading.label },
    selectable: false, draggable: false, focusable: false,
  }));
  const structuralIds = new Set([
    ...graph.principal_flows.flatMap((flow) => flow.edge_ids),
    ...graph.edges.filter((edge) => edge.principal_flow_ids.length > 0).map((edge) => edge.id),
  ]);

  const flowNodes: ProfessionalFlowNode[] = graph.nodes.map((node) => ({
    id: node.id,
    type: "professionalNode",
    position: positions.get(node.id) ?? { x: 28, y: 68 },
    selected: selection?.kind === "node" && selection.id === node.id,
    initialWidth: NODE_WIDTH,
    initialHeight: NODE_HEIGHT,
    sourcePosition: Position.Right,
    targetPosition: Position.Left,
    draggable: false,
    selectable: true,
    data: {
      label: node.label,
      type: node.type,
      group: groupLabels.get(node.group_ids[0] ?? ""),
      responsibility: node.responsibility,
      muted: Boolean(selectedFlowId && !flowNodeIds.has(node.id)),
      highlighted: flowNodeIds.has(node.id),
      ports: ports.get(node.id) ?? [],
    },
  }));

  const labels = new Map(graph.nodes.map(node => [node.id, node.label]));
  const flowEdges: Edge<OverviewEdgeData>[] = layout.routes.map(group => {
    const highlighted = group.relationshipIds.some(id => flowEdgeIds.has(id));
    const inspected = selection?.kind === "group" ? selection.id === group.id
      : selection?.kind === "edge" && group.relationshipIds.includes(selection.id);
    const hovered = hoveredEdge === group.id;
    const primary = group.relationshipIds.some(id => structuralIds.has(id));
    const color = inspected ? "#2563EB" : hovered || highlighted ? "#272E3A" : "#566273";
    const count = group.relationshipIds.length;
    const description = `${count} ${count === 1 ? "relationship" : "relationships"} from ${labels.get(group.source) ?? group.source} to ${labels.get(group.target) ?? group.target}. Select to inspect each relationship.`;
    return {
      id: group.id, source: group.source, target: group.target,
      sourceHandle: group.sourceHandle, targetHandle: group.targetHandle, type: "architecture",
      data: { points: group.points, badge: group.badge, relationshipIds: group.relationshipIds, description },
      selected: inspected, label: String(count), zIndex: inspected ? 20 : hovered ? 10 : 0,
      selectable: true, focusable: true,
      ariaLabel: description,
      markerEnd: { type: MarkerType.ArrowClosed, width: 15, height: 15, color },
      style: { stroke: color, strokeWidth: inspected ? 3 : hovered || highlighted ? 2.2 : 1.5,
        opacity: inspected || hovered || highlighted ? 1 : selection?.kind === "edge" || selection?.kind === "group" || selectedFlowId ? 0.3 : primary ? 0.7 : 0.65 },
    };
  });
  return { flowNodes: [...headings, ...flowNodes], flowEdges, bounds: layout.bounds,
    width: layout.bounds.width, height: layout.bounds.height,
    unrouted: layout.routes.filter(route => route.points.length < 2).length };
}

function RelationshipList({ professional, edges, selection, onSelect }: {
  professional: ProfessionalAnalysis; edges: ProfessionalArchitectureGraphEdge[];
  selection: Selection; onSelect?: (selection: Selection) => void;
}) {
  const labels = new Map(professional.architecture_graph.nodes.map(node => [node.id, node.label]));
  return <ul className="grid list-none gap-1 p-0">{edges.map(edge => <li key={edge.id}>
    <button type="button" className="min-h-11 w-full rounded-md border border-[var(--result-border)] px-2 py-2 text-start font-brand text-[11px] leading-relaxed [overflow-wrap:anywhere] hover:bg-[var(--result-surface-soft)] focus-visible:outline-2 focus-visible:outline-blue-600"
      style={{ borderColor: selection?.kind === "edge" && selection.id === edge.id ? "#2563EB" : undefined }}
      data-relationship-id={edge.id} aria-pressed={selection?.kind === "edge" && selection.id === edge.id}
      onClick={() => onSelect?.({ kind: "edge", id: edge.id })}>
      <span className="block font-semibold">{edge.label || shortRelationship(edge.relationship)}</span>
      {edge.source_symbol && edge.target_symbol ? <span className="block">{edge.source_symbol} → {edge.target_symbol}</span> : null}
      <span className="block text-[var(--result-muted)]">components: {labels.get(edge.source) ?? edge.source} → {labels.get(edge.target) ?? edge.target}</span>
    </button>
  </li>)}</ul>;
}

function SelectionDetails({ professional, selection, onSelect }: { professional: ProfessionalAnalysis; selection: Selection; onSelect?: (selection: Selection) => void }) {
  if (!selection) {
    return <p className="font-brand text-[12px] leading-[1.6] text-[var(--result-muted)]">Select a component or connection to see how it fits into the project.</p>;
  }
  const graph = professional.architecture_graph;
  const labelByNode = new Map(graph.nodes.map((node) => [node.id, node.label]));
  if (selection.kind === "group") {
    const group = groupRelationships(graph).find(group => group.id === selection.id);
    if (!group) return null;
    return <div>
      <h3 className="font-brand text-[14px] font-bold [overflow-wrap:anywhere]">{labelByNode.get(group.source)} → {labelByNode.get(group.target)}</h3>
      <p className="my-2 font-brand text-[12px] text-[var(--result-muted)]">{group.relationshipIds.length} relationships. Select one for its exact symbols, conditions and source evidence.</p>
      <RelationshipList professional={professional} edges={graph.edges.filter(edge => group.relationshipIds.includes(edge.id))} selection={selection} onSelect={onSelect} />
    </div>;
  }
  if (selection.kind === "node") {
    const node = graph.nodes.find((item) => item.id === selection.id);
    if (!node) return null;
    const primaryFile = node.owned_files[0] ?? node.evidence[0]?.path;
    const symbols = [...new Set([...node.owned_symbols, ...node.evidence.flatMap((item) => item.symbol ? [item.symbol] : [])])].slice(0, 3);
    return (
      <article>
        <h3 className="font-brand text-[14px] font-bold leading-tight text-[var(--result-text)]">{node.label}</h3>
        <p className="mt-2 font-brand text-[12px] leading-[1.55] text-[var(--result-muted)]">{node.responsibility}</p>
        {primaryFile ? <p className="mt-3 font-brand text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--result-label)]">Primary file</p> : null}
        {primaryFile ? <code dir="ltr" title={primaryFile} className="mt-1 block font-mono text-[10.5px] text-[var(--result-text)] [overflow-wrap:anywhere]">{shortPath(primaryFile)}</code> : null}
        {symbols.length > 0 ? <p className="mt-2 font-brand text-[10.5px] leading-[1.5] text-[var(--result-muted)]"><span className="font-semibold text-[var(--result-label)]">Key symbols:</span> {symbols.join(", ")}</p> : null}
        {node.evidence.length > 0 ? (
          <details className="mt-3 border-t border-[var(--result-border)] pt-1.5">
            <summary className="flex min-h-11 cursor-pointer items-center font-brand text-[11px] font-semibold text-[var(--result-text)]">Source details</summary>
            <EvidenceList evidence={node.evidence} />
          </details>
        ) : null}
      </article>
    );
  }

  const edge = graph.edges.find((item) => item.id === selection.id);
  if (!edge) return null;
  const primaryEvidence = edge.evidence[0];
  const siblings = graph.edges.filter(item => item.source === edge.source && item.target === edge.target);
  const symbols = [...new Set(edge.evidence.flatMap((item) => item.symbol ? [item.symbol] : []))].slice(0, 3);
  return (
    <article>
      <h3 className="font-brand text-[14px] font-bold leading-tight text-[var(--result-text)]">{shortRelationship(edge.relationship)}</h3>
      <p className="mt-2 font-brand text-[12px] leading-[1.55] text-[var(--result-text)] [overflow-wrap:anywhere]">{edge.label || shortRelationship(edge.relationship)}</p>
      {edge.conditional ? <p className="mt-1 font-brand text-[11px] text-[var(--result-muted)]">Conditional relationship</p> : null}
      <p className="mt-2 font-brand text-[12px] leading-[1.55] text-[var(--result-muted)]"><span title={edge.source_file ?? undefined}>{edge.source_symbol || labelByNode.get(edge.source) || edge.source}</span> → <span title={edge.target_file ?? undefined}>{edge.target_symbol || labelByNode.get(edge.target) || edge.target}</span></p>
      {edge.source_symbol && edge.target_symbol ? <p className="mt-1 font-brand text-[10.5px] text-[var(--result-muted)]">Components: {labelByNode.get(edge.source) ?? edge.source} → {labelByNode.get(edge.target) ?? edge.target}</p> : null}
      {primaryEvidence ? <p className="mt-3 font-brand text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--result-label)]">Primary file</p> : null}
      {primaryEvidence ? <code dir="ltr" title={primaryEvidence.path} className="mt-1 block font-mono text-[10.5px] text-[var(--result-text)] [overflow-wrap:anywhere]">{shortPath(primaryEvidence.path)}{primaryEvidence.line ? `:${primaryEvidence.line}` : ""}</code> : null}
      {symbols.length > 0 ? <p className="mt-2 font-brand text-[10.5px] leading-[1.5] text-[var(--result-muted)]"><span className="font-semibold text-[var(--result-label)]">Key symbols:</span> {symbols.join(", ")}</p> : null}
      {edge.evidence.length > 0 ? (
        <details className="mt-3 border-t border-[var(--result-border)] pt-1.5">
          <summary className="flex min-h-11 cursor-pointer items-center font-brand text-[11px] font-semibold text-[var(--result-text)]">Source details</summary>
          <p className="font-brand text-[10.5px] text-[var(--result-label)]">{edge.direct ? "Direct relationship" : "Architectural relationship"} · {confidenceLabel(edge.confidence)}</p>
          <EvidenceList evidence={edge.evidence} />
        </details>
      ) : null}
      {siblings.length > 1 ? <div className="mt-4">
        <p className="mb-2 font-brand text-[11px] font-semibold">Relationships between these components ({siblings.length})</p>
        <RelationshipList professional={professional} edges={siblings} selection={selection} onSelect={onSelect} />
      </div> : null}
    </article>
  );
}

const mobileMapQuery = "(max-width: 1023px)";
function subscribeMobileMap(callback: () => void) {
  const media = window.matchMedia(mobileMapQuery);
  media.addEventListener("change", callback);
  return () => media.removeEventListener("change", callback);
}

function mapViewport(bounds: MapRect, width: number, height: number) {
  // Keep the entire graph above the horizontal zoom controls, including on narrow screens.
  return getViewportForBounds(bounds, width, Math.max(1, height - 64), 0.05, 1, 0.08);
}

function ArchitectureViewport({ canvasRef, mobile, bounds }: { canvasRef: RefObject<HTMLDivElement | null>; mobile: boolean; bounds: MapRect }) {
  const { setViewport, viewportInitialized: ready } = useReactFlow();
  const resetView = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas || !ready) return;
    void setViewport(mapViewport(bounds, canvas.clientWidth, canvas.clientHeight));
  }, [bounds, canvasRef, setViewport, ready]);
  useEffect(() => {
    if (!ready || !canvasRef.current) return;
    const observer = new ResizeObserver(resetView);
    observer.observe(canvasRef.current);
    resetView();
    return () => observer.disconnect();
  }, [canvasRef, ready, resetView]);
  return <Controls showInteractive={false} showFitView={false} position={mobile ? "bottom-left" : "bottom-right"}
    style={{ flexDirection: "row" }} className="results-map-controls !rounded-[8px] !border !border-[var(--result-border)] !bg-[var(--result-card-bg)] !shadow-none">
    <ControlButton onClick={resetView} title="Fit view" aria-label="Fit view">
      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M7 3H3v4m10-4h4v4M3 13v4h4m10-4v4h-4" /></svg>
    </ControlButton>
  </Controls>;
}

function ArchitectureAtAGlance({ professional }: { professional: ProfessionalAnalysis }) {
  const summary = professional.architecture_summary;
  return (
    <div className="grid gap-px border-t border-[var(--result-border)] bg-[var(--result-border)] sm:grid-cols-2 xl:grid-cols-4">
      <article className="min-w-0 bg-[var(--result-card-bg)] px-5 py-4 sm:px-6">
        <h3 className="font-brand text-[10px] font-bold uppercase tracking-[0.13em] text-[var(--result-label)]">How it runs</h3>
        <ul className="mt-2 grid list-none gap-2 p-0">
          {summary.runtime_units.slice(0, 3).map((unit) => <li key={unit.id}><span className="block font-brand text-[12.5px] font-bold text-[var(--result-text)]">{unit.name}</span><span className="mt-0.5 block font-brand text-[10.5px] text-[var(--result-muted)]">{humanize(unit.type)}</span></li>)}
        </ul>
      </article>
      <article className="min-w-0 bg-[var(--result-card-bg)] px-5 py-4 sm:px-6">
        <h3 className="font-brand text-[10px] font-bold uppercase tracking-[0.13em] text-[var(--result-label)]">Main components</h3>
        <ul className="mt-2 grid list-none gap-1.5 p-0">
          {summary.components.slice(0, 6).map((component) => <li key={component.id} className="font-brand text-[11.5px] font-semibold leading-[1.35] text-[var(--result-text)]">{component.name}</li>)}
        </ul>
      </article>
      <article className="min-w-0 bg-[var(--result-card-bg)] px-5 py-4 sm:px-6">
        <h3 className="font-brand text-[10px] font-bold uppercase tracking-[0.13em] text-[var(--result-label)]">Main flows</h3>
        <ul className="mt-2 grid list-none gap-1.5 p-0">
          {professional.architecture_graph.principal_flows.slice(0, 3).map((flow) => <li key={flow.id} title={flow.name} className="font-brand text-[11.5px] font-semibold leading-[1.35] text-[var(--result-text)]">{shortFlowLabel(flow.name)}</li>)}
        </ul>
      </article>
      <article className="min-w-0 bg-[var(--result-card-bg)] px-5 py-4 sm:px-6">
        <h3 className="font-brand text-[10px] font-bold uppercase tracking-[0.13em] text-[var(--result-label)]">Cross-cutting concerns</h3>
        {professional.concerns.length > 0 ? <ul className="mt-2 grid list-none gap-1.5 p-0">{professional.concerns.map((concern) => <li key={concern.id} className="font-brand text-[11.5px] font-semibold leading-[1.35] text-[var(--result-text)]">{humanize(concern.type)}</li>)}</ul> : <p className="mt-2 font-brand text-[11px] text-[var(--result-muted)]">None highlighted</p>}
      </article>
    </div>
  );
}

function ProfessionalArchitecture({ professional }: { professional: ProfessionalAnalysis }) {
  const canvasRef = useRef<HTMLDivElement>(null);
  const mobile = useSyncExternalStore(subscribeMobileMap, () => window.matchMedia(mobileMapQuery).matches, () => false);
  const firstFlow = professional.architecture_graph.principal_flows[0];
  const [selectedFlowId, setSelectedFlowId] = useState<string | null>(firstFlow?.id ?? null);
  const [selection, setSelection] = useState<Selection>(() => firstFlow?.node_ids[0] ? { kind: "node", id: firstFlow.node_ids[0] } : null);
  const [hoveredEdge, setHoveredEdge] = useState<string | null>(null);
  const layout = useMemo(() => createProjectMapLayout(professional.architecture_graph, mobile), [professional, mobile]);
  const graph = useMemo(() => buildProfessionalGraph(professional, selectedFlowId, selection, hoveredEdge, mobile, layout), [professional, selectedFlowId, selection, hoveredEdge, mobile, layout]);
  const concerns = professional.concerns ?? [];
  const limitations = professional.limitations ?? [];
  const selectedFlow = professional.architecture_graph.principal_flows.find((flow) => flow.id === selectedFlowId);
  const hasUnverifiedStep = selectedFlow?.node_ids.some((id, index, ids) => {
    const next = ids[index + 1];
    return next && !professional.architecture_graph.edges.some((edge) =>
      (edge.source === id && edge.target === next) || (edge.source === next && edge.target === id));
  });
  const selectFlow = (flowId: string | null) => {
    setSelectedFlowId(flowId);
    const flow = professional.architecture_graph.principal_flows.find((item) => item.id === flowId);
    setSelection(flow?.node_ids[0] ? { kind: "node", id: flow.node_ids[0] } : null);
  };

  return (
    <section aria-labelledby="architecture-heading">
      <header className="grid gap-2 px-5 py-5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end sm:px-7 lg:px-8">
        <div className="min-w-0">
          <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">{APP_COPY.architecture.eyebrow}</p>
          <h2 id="architecture-heading" className="mt-2 font-brand text-[22px] font-bold leading-[1.1] tracking-[-0.032em] text-[var(--result-text)] sm:text-[24px]">Project Map</h2>
        </div>
        <p className="font-brand text-[11px] font-semibold text-[var(--result-label)]"><span className="text-[var(--result-text)]">{professional.architecture_graph.nodes.length}</span> components <span className="mx-2 text-[var(--result-border-strong)]">/</span> <span className="text-[var(--result-text)]">{professional.architecture_graph.edges.length}</span> connections</p>
      </header>

      <ArchitectureAtAGlance professional={professional} />

      {professional.architecture_graph.principal_flows.length > 0 ? (
        <div className="results-map-filters border-t border-[var(--result-border)] px-5 py-4 sm:px-7 lg:px-8">
          <div className="flex flex-wrap items-center gap-2">
            <span className="me-1 font-brand text-[10px] font-bold uppercase tracking-[0.14em] text-[var(--result-label)]">Explore a flow</span>
            <button type="button" aria-pressed={selectedFlowId === null} onClick={() => selectFlow(null)} className={cn("min-h-11 rounded-[5px] border px-3 font-brand text-[11.5px] font-semibold shadow-none transition-colors hover:border-[var(--result-border-strong)] hover:bg-[var(--result-surface-soft)] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--focus-ring)] focus-visible:ring-offset-2", selectedFlowId === null ? "border-[var(--result-border-strong)] bg-[var(--result-surface-soft)] text-[var(--result-text)]" : "border-[var(--result-border)] bg-[var(--result-card-bg)] text-[var(--result-muted)]")}>All</button>
            {professional.architecture_graph.principal_flows.map((flow) => (
              <button key={flow.id} type="button" title={flow.name} aria-label={flow.name} aria-pressed={selectedFlowId === flow.id} onClick={() => selectFlow(flow.id)} className={cn("min-h-11 rounded-[5px] border px-3 font-brand text-[11.5px] font-semibold shadow-none transition-colors hover:border-[var(--result-border-strong)] hover:bg-[var(--result-surface-soft)] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--focus-ring)] focus-visible:ring-offset-2", selectedFlowId === flow.id ? "border-[var(--result-border-strong)] bg-[var(--result-surface-soft)] text-[var(--result-text)]" : "border-[var(--result-border)] bg-[var(--result-card-bg)] text-[var(--result-muted)]")}>{shortFlowLabel(flow.name)}</button>
            ))}
          </div>
          {selectedFlow ? <p className="mt-2 font-brand text-[11.5px] leading-[1.55] text-[var(--result-muted)]">{selectedFlow.name}</p> : null}
        </div>
      ) : null}

      <div className="results-map-key" aria-label="Component colors">
        <span data-tone="api">{professional.architecture_graph.nodes.some(node => node.type === "library_builder") ? "Public APIs" : "API / Server"}</span><span data-tone="logic">Execution / Logic</span>
        <span data-tone="data">State / Data</span><span data-tone="auth">Auth / Security</span>
        <span data-tone="support">Integrations / Configuration</span>
      </div>
      {hasUnverifiedStep ? <p className="results-map-guidance">The highlighted subsystems include branches; their list is not a strict execution order.</p> : null}
      <p className="results-map-guidance">{selectedFlow ? "Follow the highlighted flow. Other components remain available for context." : "Components grouped by role. Connections show how they work together."}</p>
      <p className="results-map-guidance">Overview connections group relationships in one direction; numbers show relationship counts. Select a connection to inspect every relationship. Crossing lines do not indicate a connection.</p>
      {graph.unrouted > 0 ? <p className="results-map-guidance">{graph.unrouted} connections could not be routed clearly. Every relationship remains available in All connections.</p> : null}
      <div className="results-map-frame border-t border-[var(--result-border)] p-3 sm:p-4">
        <div className="mx-auto max-w-[1120px] overflow-hidden rounded-[14px] border border-[var(--result-border)] bg-[var(--result-card-bg)] xl:grid xl:grid-cols-[minmax(0,1fr)_270px]">
          <div className="min-w-0">
            {mobile ? <p className="results-map-touch-hint">Drag to explore more components. Pinch or use the controls to zoom.</p> : null}
            <div ref={canvasRef} className="results-map-canvas w-full" style={{ aspectRatio: `${graph.width} / ${graph.height}`, minHeight: mobile ? 280 : 340, maxHeight: mobile ? 440 : 600 }}
              onKeyDown={(event) => {
                if (event.key !== "Enter" && event.key !== " ") return;
                const target = event.target as Element;
                const edgeId = target.closest(".react-flow__edge")?.getAttribute("data-id");
                const nodeId = target.closest(".react-flow__node")?.getAttribute("data-id");
                if (edgeId || nodeId) {
                  event.preventDefault();
                  setSelection(edgeId ? { kind: "group", id: edgeId } : { kind: "node", id: nodeId! });
                }
              }}>
              <ReactFlow
                className="wajeez-architecture-flow"
                nodes={graph.flowNodes}
                edges={graph.flowEdges.map(edge => ({ ...edge, data: { ...edge.data!,
                  onSelect: () => setSelection({ kind: "group", id: edge.id }),
                  onHover: (hovered: boolean) => setHoveredEdge(hovered ? edge.id : null),
                } }))}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                onNodeClick={(_, node) => setSelection({ kind: "node", id: node.id })}
                onEdgeClick={(_, edge) => setSelection({ kind: "group", id: edge.id })}
                onEdgeMouseEnter={(_, edge) => setHoveredEdge(edge.id)}
                onEdgeMouseLeave={() => setHoveredEdge(null)}
                onPaneClick={() => setSelection(null)}
                minZoom={0.05}
                maxZoom={mobile ? 2 : 1.15}
                nodesDraggable={false}
                nodesConnectable={false}
                panOnDrag
                panOnScroll={false}
                zoomOnScroll={false}
                zoomOnPinch
                zoomOnDoubleClick={false}
                preventScrolling={mobile}
                proOptions={{ hideAttribution: true }}
              >
                <Background id="professional-architecture-grid" variant={BackgroundVariant.Dots} gap={24} size={1} color="var(--grid-line)" />
                <ArchitectureViewport canvasRef={canvasRef} mobile={mobile} bounds={layout.bounds} />
              </ReactFlow>
            </div>
          </div>
          <aside aria-live="polite" className="min-w-0 min-h-[108px] border-t border-[var(--result-border)] bg-[var(--result-surface-soft)] px-4 py-4 [overflow-wrap:anywhere] sm:px-5 xl:border-s xl:border-t-0">
            <p className="mb-3 font-brand text-[9.5px] font-bold uppercase tracking-[0.12em] text-[var(--result-label)]">Architecture details</p>
            <SelectionDetails professional={professional} selection={selection} onSelect={setSelection} />
            <details className="results-map-connections">
              <summary>All connections ({professional.architecture_graph.edges.length})</summary>
              <ul>{professional.architecture_graph.edges.map((edge) => <li key={edge.id}>
                <button type="button" aria-pressed={selection?.kind === "edge" && selection.id === edge.id} onClick={() => setSelection({ kind: "edge", id: edge.id })}>
                  {edge.source_symbol && edge.target_symbol ? <>
                    <span>{edge.label}</span>
                    <span> (components: {professional.architecture_graph.nodes.find((node) => node.id === edge.source)?.label ?? edge.source} → {professional.architecture_graph.nodes.find((node) => node.id === edge.target)?.label ?? edge.target})</span>
                  </> : <>
                  {professional.architecture_graph.nodes.find((node) => node.id === edge.source)?.label ?? edge.source}
                  <span> {edge.conditional && !/\b(?:when|if|optional|configured)\b/i.test(edge.label || "") ? `When configured: ${edge.label || shortRelationship(edge.relationship)}` : edge.label || shortRelationship(edge.relationship)} &rarr; </span>
                  {professional.architecture_graph.nodes.find((node) => node.id === edge.target)?.label ?? edge.target}
                  </>}
                </button>
              </li>)}</ul>
            </details>
          </aside>
        </div>
      </div>

      {concerns.length > 0 ? (
        <div className="border-t border-[var(--result-border)] px-5 py-4 sm:px-7 lg:px-8">
          <p className="font-brand text-[10px] font-bold uppercase tracking-[0.14em] text-[var(--result-label)]">Cross-cutting concerns</p>
          <div className="mt-2 grid gap-x-6 gap-y-3 sm:grid-cols-2">
            {concerns.map((concern) => (
              <article key={concern.id} className="min-w-0 border-s-2 border-[var(--result-border-strong)] ps-3">
                <h3 className="font-brand text-[12.5px] font-bold text-[var(--result-text)]">{humanize(concern.type)}</h3>
                <p className="mt-1 line-clamp-3 font-brand text-[11.5px] leading-[1.5] text-[var(--result-muted)] [overflow-wrap:anywhere]">{concern.mechanism}</p>
              </article>
            ))}
          </div>
        </div>
      ) : null}

      {limitations.length > 0 ? (
        <div className="border-t border-[var(--result-border)] px-5 py-4 sm:px-7 lg:px-8">
          <p className="font-brand text-[10px] font-bold uppercase tracking-[0.14em] text-[var(--result-label)]">Usage notes</p>
          <ul className="mt-2 grid list-none gap-1.5 p-0">{limitations.slice(0, 3).map((item) => <li key={`${item.subject}-${item.reason}`} className="font-brand text-[12px] leading-[1.55] text-[var(--result-muted)]"><span className="font-semibold text-[var(--result-text)]">{item.subject}:</span> {item.reason}{item.related_paths.length > 0 ? <code dir="ltr" className="ms-1 font-mono text-[10.5px] text-[var(--result-label)]">{shortPath(item.related_paths[0])}</code> : null}</li>)}</ul>
        </div>
      ) : null}
    </section>
  );
}

function LegacyArchitecture({ architectureMap }: { architectureMap?: ArchitectureMap | null }) {
  const nodes = architectureMap?.nodes ?? [];
  return (
    <section aria-labelledby="architecture-heading">
      <header className="px-5 py-5 sm:px-7 lg:px-8">
        <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">{APP_COPY.architecture.eyebrow}</p>
        <h2 id="architecture-heading" className="mt-2 font-brand text-[22px] font-bold text-[var(--result-text)] sm:text-[24px]">Project Map</h2>
        <p className="mt-2 max-w-[720px] font-brand text-[13.5px] leading-[1.6] text-[var(--result-muted)]">{architectureMap?.summary || APP_COPY.architecture.empty}</p>
      </header>
      {nodes.length > 0 ? (
        <div className="grid gap-2.5 border-t border-[var(--result-border)] p-4 sm:grid-cols-2 sm:p-5">
          {nodes.slice(0, 8).map((node) => (
            <article key={node.id} className="rounded-[12px] border border-[var(--result-border)] bg-[var(--result-card-bg)] px-4 py-3">
              <p className="font-brand text-[9.5px] font-bold uppercase tracking-[0.1em] text-[var(--result-label)]">{humanize(node.type)}</p>
              <h3 className="mt-1 font-brand text-[13.5px] font-bold text-[var(--result-text)]">{node.label}</h3>
              <p className="mt-1 font-brand text-[12px] leading-[1.55] text-[var(--result-muted)]">{node.description}</p>
            </article>
          ))}
        </div>
      ) : null}
    </section>
  );
}

function LimitedProfessionalArchitecture({ professional }: { professional: ProfessionalAnalysis }) {
  const limitation = professional.limitations.find((item) =>
    item.subject.toLowerCase().includes("architecture analysis"),
  ) ?? professional.limitations[0];
  return (
    <section aria-labelledby="architecture-heading">
      <header className="px-5 py-5 sm:px-7 lg:px-8">
        <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">{APP_COPY.architecture.eyebrow}</p>
        <h2 id="architecture-heading" className="mt-2 font-brand text-[22px] font-bold text-[var(--result-text)] sm:text-[24px]">Project Map</h2>
      </header>
      <div className="border-t border-[var(--result-border)] px-5 py-5 sm:px-7 lg:px-8">
        <div className="max-w-[720px] border-s-2 border-[var(--result-border-strong)] ps-4">
          <p className="font-brand text-[13.5px] font-semibold leading-[1.55] text-[var(--result-text)]">There is not enough source detail to draw a useful project map from this analysis.</p>
          {limitation ? <p className="mt-1.5 font-brand text-[12px] leading-[1.55] text-[var(--result-muted)]">{limitation.reason}</p> : null}
          <p className="mt-2 font-brand text-[11px] font-semibold text-[var(--result-label)]">Basic repository information remains available in the sections above.</p>
        </div>
      </div>
    </section>
  );
}

export default function ArchitectureMapSection({
  architectureMap,
  professionalAnalysis,
}: ArchitectureMapSectionProps) {
  if (professionalAnalysis) {
    return professionalAnalysis.architecture_graph.nodes.length > 0
      ? <ProfessionalArchitecture professional={professionalAnalysis} />
      : <LimitedProfessionalArchitecture professional={professionalAnalysis} />;
  }
  return <LegacyArchitecture architectureMap={architectureMap} />;
}
