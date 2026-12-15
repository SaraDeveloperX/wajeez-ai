import type { ProfessionalAnalysis } from "@/types/wajeez";

type Graph = ProfessionalAnalysis["architecture_graph"];
export type Point = { x: number; y: number };
export type MapRect = Point & { width: number; height: number };
export type MapPort = { id: string; side: "left" | "right"; offset: number; kind: "source" | "target" };
export const NODE_WIDTH = 206;
export const NODE_HEIGHT = 116;
const GAP_X = 112;
const GAP_Y = 112;
const BADGE_SIZE = 28;

// Presentation-only identity. Original nodes and relationship IDs are never replaced in data.
export const overviewId = (source: string, target: string) => `overview:${JSON.stringify([source, target])}`;
export function groupRelationships(graph: Graph) {
  const groups = new Map<string, { id: string; source: string; target: string; relationshipIds: string[] }>();
  for (const edge of graph.edges) {
    const id = overviewId(edge.source, edge.target);
    const group = groups.get(id) ?? { id, source: edge.source, target: edge.target, relationshipIds: [] };
    group.relationshipIds.push(edge.id);
    groups.set(id, group);
  }
  return [...groups.values()];
}

// Keep the existing presentation categories; this does not classify source evidence.
function nodeStage(type: string) {
  if (type === "library_builder") return 0;
  if (type === "external_caller") return 1;
  if (["state_subsystem", "runtime_context", "persistence"].includes(type)) return 3;
  if (/entry|cli|ui_page|interface|route_handler|external_caller/.test(type)) return 0;
  if (/route|server|runtime_deployable/.test(type)) return 1;
  if (/data|model|storage|external|integration|config|infra/.test(type)) return 3;
  return 2;
}

const inflate = (r: MapRect, padding: number): MapRect => ({ x: r.x - padding, y: r.y - padding, width: r.width + padding * 2, height: r.height + padding * 2 });
const overlaps = (a: MapRect, b: MapRect) => a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y;
function hits(a: Point, b: Point, r: MapRect) {
  return a.x === b.x
    ? a.x > r.x && a.x < r.x + r.width && Math.max(a.y, b.y) > r.y && Math.min(a.y, b.y) < r.y + r.height
    : a.y > r.y && a.y < r.y + r.height && Math.max(a.x, b.x) > r.x && Math.min(a.x, b.x) < r.x + r.width;
}
type Segment = { a: Point; b: Point };
const segments = (points: Point[]): Segment[] => points.slice(1).map((b, i) => ({ a: points[i], b }));
function sharesRun(a: Point, b: Point, s: Segment) {
  if (a.x === b.x && s.a.x === s.b.x && Math.abs(a.x - s.a.x) < 6) return Math.min(Math.max(a.y, b.y), Math.max(s.a.y, s.b.y)) > Math.max(Math.min(a.y, b.y), Math.min(s.a.y, s.b.y));
  if (a.y === b.y && s.a.y === s.b.y && Math.abs(a.y - s.a.y) < 6) return Math.min(Math.max(a.x, b.x), Math.max(s.a.x, s.b.x)) > Math.max(Math.min(a.x, b.x), Math.min(s.a.x, s.b.x));
  return false;
}
function crosses(a: Point, b: Point, s: Segment) {
  const h = a.y === b.y ? { a, b } : s;
  const v = a.y === b.y ? s : { a, b };
  return h.a.y === h.b.y && v.a.x === v.b.x && v.a.x > Math.min(h.a.x, h.b.x) && v.a.x < Math.max(h.a.x, h.b.x) && h.a.y > Math.min(v.a.y, v.b.y) && h.a.y < Math.max(v.a.y, v.b.y);
}

// Orthogonal visibility-grid search: obstacles and occupied line segments are hard constraints.
// Perpendicular crossings have a cost, and are rendered with a gap rather than a junction.
function route(start: Point, end: Point, obstacles: MapRect[], occupied: Segment[], frame: MapRect): Point[] {
  const xs = new Set([frame.x, frame.x + frame.width, start.x, end.x]);
  const ys = new Set([frame.y, frame.y + frame.height, start.y, end.y]);
  for (const r of obstacles) {
    xs.add(r.x - 8); xs.add(r.x + r.width + 8);
    ys.add(r.y - 8); ys.add(r.y + r.height + 8);
  }
  for (const s of occupied) for (const p of [s.a, s.b]) {
    xs.add(p.x - 12); xs.add(p.x + 12);
    ys.add(p.y - 12); ys.add(p.y + 12);
  }
  const xx = [...xs].filter(x => x >= frame.x && x <= frame.x + frame.width).sort((a, b) => a - b);
  const yy = [...ys].filter(y => y >= frame.y && y <= frame.y + frame.height).sort((a, b) => a - b);
  const point = (cell: number): Point => ({ x: xx[cell % xx.length], y: yy[Math.floor(cell / xx.length)] });
  const startCell = yy.indexOf(start.y) * xx.length + xx.indexOf(start.x);
  const endCell = yy.indexOf(end.y) * xx.length + xx.indexOf(end.x);
  type Entry = { state: number; cost: number; score: number };
  const heap: Entry[] = [];
  const push = (entry: Entry) => {
    heap.push(entry);
    let i = heap.length - 1;
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (heap[parent].score <= entry.score) break;
      heap[i] = heap[parent]; i = parent;
    }
    heap[i] = entry;
  };
  const pop = () => {
    const first = heap[0], last = heap.pop()!;
    if (heap.length) {
      let i = 0;
      while (i * 2 + 1 < heap.length) {
        let child = i * 2 + 1;
        if (child + 1 < heap.length && heap[child + 1].score < heap[child].score) child++;
        if (heap[child].score >= last.score) break;
        heap[i] = heap[child]; i = child;
      }
      heap[i] = last;
    }
    return first;
  };
  const costs = new Map<number, number>([[startCell * 3, 0]]);
  const previous = new Map<number, number>();
  push({ state: startCell * 3, cost: 0, score: 0 });
  while (heap.length) {
    const current = pop();
    if (current.cost !== costs.get(current.state)) continue;
    const cell = Math.floor(current.state / 3), direction = current.state % 3;
    if (cell === endCell) {
      const path: Point[] = [];
      let state: number | undefined = current.state;
      while (state !== undefined) { path.push(point(Math.floor(state / 3))); state = previous.get(state); }
      return path.reverse().filter((p, i, all) => i === 0 || i === all.length - 1 || !((all[i - 1].x === p.x && p.x === all[i + 1].x) || (all[i - 1].y === p.y && p.y === all[i + 1].y)));
    }
    const x = cell % xx.length, y = Math.floor(cell / xx.length), a = point(cell);
    const neighbors = [x > 0 ? cell - 1 : -1, x + 1 < xx.length ? cell + 1 : -1, y > 0 ? cell - xx.length : -1, y + 1 < yy.length ? cell + xx.length : -1];
    for (const next of neighbors) {
      if (next < 0) continue;
      const b = point(next), dir = a.x === b.x ? 2 : 1;
      if (obstacles.some(r => hits(a, b, r)) || occupied.some(s => sharesRun(a, b, s))) continue;
      const cost = current.cost + Math.abs(a.x - b.x) + Math.abs(a.y - b.y) + (direction && direction !== dir ? 24 : 0) + occupied.filter(s => crosses(a, b, s)).length * 48;
      const state = next * 3 + dir;
      if (cost >= (costs.get(state) ?? Infinity)) continue;
      costs.set(state, cost); previous.set(state, current.state);
      push({ state, cost, score: cost + Math.abs(b.x - end.x) + Math.abs(b.y - end.y) });
    }
  }
  // Never draw an unverified shortcut through a component. The relationship remains in Details.
  return [];
}

export function createProjectMapLayout(graph: Graph, mobile = false) {
  const groups = groupRelationships(graph);
  const adjacency = new Map(graph.nodes.map(n => [n.id, new Set<string>()]));
  for (const g of groups) { adjacency.get(g.source)?.add(g.target); adjacency.get(g.target)?.add(g.source); }
  const ordered: Graph["nodes"] = [];
  for (let stage = 0; stage < 4; stage++) {
    const remaining = graph.nodes.filter(n => nodeStage(n.type) === stage);
    while (remaining.length) {
      const last = ordered.at(-1)?.id;
      remaining.sort((a, b) => Number(adjacency.get(b.id)?.has(last ?? "")) - Number(adjacency.get(a.id)?.has(last ?? "")) || (adjacency.get(b.id)?.size ?? 0) - (adjacency.get(a.id)?.size ?? 0));
      ordered.push(remaining.shift()!);
    }
  }
  const columns = Math.min(mobile ? 2 : 3, Math.max(1, ordered.length));
  const positions = new Map<string, Point>();
  const ports = new Map<string, MapPort[]>(graph.nodes.map(n => [n.id, []]));
  const headings: Array<{ id: string; label: string; rect: MapRect }> = [];
  const labels = graph.nodes.some(n => n.type === "library_builder") ? ["Authoring / Caller", "Interfaces", "Execution", "State / Services"] : ["Entry / Interface", "Application / API", "Service / Logic", "Data / External"];
  ordered.forEach((node, index) => {
    const column = index % columns, row = Math.floor(index / columns);
    const position = { x: 64 + column * (NODE_WIDTH + GAP_X), y: 80 + row * (NODE_HEIGHT + GAP_Y) };
    positions.set(node.id, position);
    if (column === 0 || nodeStage(ordered[index - 1].type) !== nodeStage(node.type)) headings.push({ id: `presentation-stage-${row}-${column}`, label: labels[nodeStage(node.type)], rect: { x: position.x, y: position.y - 34, width: NODE_WIDTH, height: 22 } });
  });
  const nodeRects = graph.nodes.map(n => ({ ...positions.get(n.id)!, width: NODE_WIDTH, height: NODE_HEIGHT }));
  const rectangles = [...nodeRects, ...headings.map(h => h.rect)];
  const frame = { x: 0, y: 0, width: columns * (NODE_WIDTH + GAP_X) + 64, height: Math.ceil(ordered.length / columns) * (NODE_HEIGHT + GAP_Y) + 96 };
  const obstacles = rectangles.map(r => inflate(r, 10));
  const occupied: Segment[] = [];
  for (const g of groups) {
    const source = positions.get(g.source), target = positions.get(g.target);
    if (!source || !target) continue;
    const forward = target.x > source.x;
    ports.get(g.source)!.push({ id: `${g.id}:source`, kind: "source", side: forward || source.x === target.x ? "right" : "left", offset: 0 });
    ports.get(g.target)!.push({ id: `${g.id}:target`, kind: "target", side: forward ? "left" : "right", offset: 0 });
  }
  for (const list of ports.values()) for (const side of ["left", "right"] as const) {
    const members = list.filter(p => p.side === side);
    members.forEach((p, i) => { p.offset = Math.round(16 + (i + 1) * (NODE_HEIGHT - 32) / (members.length + 1)); });
  }
  // Reserve every endpoint before routing; a previous line must not corner a later port.
  const portGuards: Array<{ id: string; rect: MapRect }> = [];
  for (const [id, list] of ports) {
    const position = positions.get(id)!;
    for (const port of list) {
      const a = { x: position.x + (port.side === "right" ? NODE_WIDTH : 0), y: position.y + port.offset };
      const b = { x: a.x + (port.side === "right" ? 24 : -24), y: a.y };
      occupied.push({ a, b });
      portGuards.push({ id: port.id, rect: { x: b.x - 3, y: b.y - 3, width: 6, height: 6 } });
    }
  }
  const routes = groups.map(g => {
    const source = positions.get(g.source), target = positions.get(g.target);
    const sourcePort = ports.get(g.source)?.find(p => p.id === `${g.id}:source`);
    const targetPort = ports.get(g.target)?.find(p => p.id === `${g.id}:target`);
    if (!source || !target || !sourcePort || !targetPort) return { ...g, points: [] as Point[], badge: null as MapRect | null, sourceHandle: "", targetHandle: "" };
    const endpoint = (p: Point, port: MapPort): Point => ({ x: p.x + (port.side === "right" ? NODE_WIDTH : 0), y: p.y + port.offset });
    const a = endpoint(source, sourcePort), b = endpoint(target, targetPort);
    const start = { x: a.x + (sourcePort.side === "right" ? 24 : -24), y: a.y };
    const end = { x: b.x + (targetPort.side === "right" ? 24 : -24), y: b.y };
    const routeObstacles = [...obstacles, ...portGuards.filter(p => p.id !== sourcePort.id && p.id !== targetPort.id).map(p => p.rect)];
    const middle = route(start, end, routeObstacles, occupied, frame);
    const points = middle.length ? [a, ...middle, b] : [];
    occupied.push(...segments(points));
    return { ...g, points, badge: null as MapRect | null, sourceHandle: sourcePort.id, targetHandle: targetPort.id };
  });
  // Place count badges after all routes. A badge must never force another relationship out.
  for (const current of [...routes].sort((a, b) => b.relationshipIds.length - a.relationshipIds.length)) {
    const otherSegments = routes.filter(r => r.id !== current.id).flatMap(r => segments(r.points));
    const runs = segments(current.points).sort((s, t) => Math.hypot(t.b.x - t.a.x, t.b.y - t.a.y) - Math.hypot(s.b.x - s.a.x, s.b.y - s.a.y));
    for (const s of runs) {
      if (current.badge) break;
      if (Math.hypot(s.b.x - s.a.x, s.b.y - s.a.y) < BADGE_SIZE + 16) continue;
      for (const fraction of [0.5, 0.25, 0.75]) {
        const candidate = { x: s.a.x + (s.b.x - s.a.x) * fraction - BADGE_SIZE / 2, y: s.a.y + (s.b.y - s.a.y) * fraction - BADGE_SIZE / 2, width: BADGE_SIZE, height: BADGE_SIZE };
        if (obstacles.some(r => overlaps(candidate, r)) || portGuards.some(p => overlaps(inflate(candidate, 6), p.rect)) || otherSegments.some(p => hits(p.a, p.b, inflate(candidate, 6)))) continue;
        current.badge = candidate; obstacles.push(inflate(candidate, 6)); break;
      }
    }
  }
  const bounds = { x: 16, y: 16, width: 1, height: 1 };
  const all = [...rectangles.flatMap(r => [{ x: r.x, y: r.y }, { x: r.x + r.width, y: r.y + r.height }]), ...routes.flatMap(r => r.points), ...routes.flatMap(r => r.badge ? [{ x: r.badge.x, y: r.badge.y }, { x: r.badge.x + r.badge.width, y: r.badge.y + r.badge.height }] : [])];
  if (all.length) {
    bounds.x = Math.min(...all.map(p => p.x)) - 24; bounds.y = Math.min(...all.map(p => p.y)) - 24;
    bounds.width = Math.max(...all.map(p => p.x)) - bounds.x + 24; bounds.height = Math.max(...all.map(p => p.y)) - bounds.y + 24;
  }
  return { positions, ports, headings, routes, bounds };
}
