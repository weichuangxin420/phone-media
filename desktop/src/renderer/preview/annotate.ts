/**
 * 预览标注的几何与绘制逻辑（纯函数，无 DOM 依赖）。
 *
 * 坐标一律使用相对图片内容区的归一化值（0..1，左上原点）：显示用的画布会随
 * 缩放/平移变化，导出时又按原图分辨率重新绘制，二者共用同一份形状数据，
 * 因此不能把像素坐标存进形状里。
 */

export type AnnotationTool = "arrow" | "rect";

export interface AnnotationShape {
  tool: AnnotationTool;
  /** CSS 颜色值，取值来自 ANNOTATION_COLORS。 */
  color: string;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface AnnotationColor {
  id: string;
  label: string;
  value: string;
}

/** 基础颜色：白/黑用于深浅两种底色，其余是常用的强调色。 */
export const ANNOTATION_COLORS: readonly AnnotationColor[] = [
  { id: "red", label: "红", value: "#e5484d" },
  { id: "orange", label: "橙", value: "#f59e0b" },
  { id: "green", label: "绿", value: "#16a34a" },
  { id: "blue", label: "蓝", value: "#2563eb" },
  { id: "black", label: "黑", value: "#1d1c19" },
  { id: "white", label: "白", value: "#ffffff" },
];

export const DEFAULT_ANNOTATION_COLOR = ANNOTATION_COLORS[0].value;

export const ANNOTATION_TOOLS: readonly { id: AnnotationTool; label: string }[] = [
  { id: "arrow", label: "箭头" },
  { id: "rect", label: "画框" },
];

/**
 * 判定「这是一次有意的绘制」而非误点：归一化跨度小于该阈值时丢弃。
 * 阈值取 1.2%，1000px 宽的图上约 12px。
 */
export const MIN_SHAPE_SPAN = 0.012;

/** 线宽按图片较长边等比缩放：显示画布与导出画布上的视觉粗细一致。 */
const STROKE_RATIO = 0.005;

/** 箭头头部相对线宽的倍数。 */
const ARROW_HEAD_RATIO = 5;

/** 箭头头部最多占箭杆长度的比例。 */
const ARROW_HEAD_MAX_RATIO = 0.35;

/** 箭头头部分叉的半角（弧度）。 */
const ARROW_HEAD_ANGLE = 0.42;

/** 把任意数值夹到 0..1；NaN/Infinity 归零。 */
export function clampUnit(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(1, Math.max(0, value));
}

/**
 * 规范化形状：四个坐标夹到 0..1；画框再按最小/最大值排序，
 * 这样从任意方向拖出的矩形都能用同一个左上→右下的表示。
 * 箭头保留起止方向（方向决定箭头朝哪边）。
 */
export function normalizeShape(shape: AnnotationShape): AnnotationShape {
  const x0 = clampUnit(shape.x0);
  const y0 = clampUnit(shape.y0);
  const x1 = clampUnit(shape.x1);
  const y1 = clampUnit(shape.y1);
  if (shape.tool === "rect") {
    return {
      ...shape,
      x0: Math.min(x0, x1),
      x1: Math.max(x0, x1),
      y0: Math.min(y0, y1),
      y1: Math.max(y0, y1),
    };
  }
  return { ...shape, x0, y0, x1, y1 };
}

/** 撤销最后一条标注：数组尾部即最近一次绘制，空列表返回新的空数组。 */
export function undoLastShape(shapes: readonly AnnotationShape[]): AnnotationShape[] {
  return shapes.length === 0 ? [] : shapes.slice(0, -1);
}

/** 标注撤销快捷键的按键字段（不依赖 DOM KeyboardEvent，便于单测）。 */
export interface AnnotationShortcutLike {
  key: string;
  metaKey: boolean;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
}

/**
 * 是否按下撤销快捷键：macOS 的 ⌘Z 与 Windows/Linux 的 Ctrl+Z 都接受；
 * 带 Shift/Alt 的组合暂不支持，交给系统默认行为。
 */
export function isAnnotationUndoShortcut(event: AnnotationShortcutLike): boolean {
  return (
    (event.metaKey || event.ctrlKey) &&
    !event.shiftKey &&
    !event.altKey &&
    event.key.toLowerCase() === "z"
  );
}

/** 归一化跨度是否足够大，避免单击或抖动留下一个看不见的形状。 */
export function isMeaningfulShape(shape: AnnotationShape): boolean {
  const span = Math.max(Math.abs(shape.x1 - shape.x0), Math.abs(shape.y1 - shape.y0));
  return Number.isFinite(span) && span >= MIN_SHAPE_SPAN;
}

/** 线宽像素值：按较长边等比缩放，并保证小图上也可见。 */
export function strokeWidthFor(width: number, height: number): number {
  const longest = Math.max(width, height);
  if (!Number.isFinite(longest) || longest <= 0) return 1.5;
  return Math.max(1.5, longest * STROKE_RATIO);
}

export interface Point {
  x: number;
  y: number;
}

/**
 * 箭头头部的三个点（像素坐标）：箭尖 + 两个分叉点。
 * 箭杆为零长度时返回 null（无从判断方向）。
 */
export function arrowHeadPoints(shape: AnnotationShape, width: number, height: number): [Point, Point, Point] | null {
  const x0 = shape.x0 * width;
  const y0 = shape.y0 * height;
  const x1 = shape.x1 * width;
  const y1 = shape.y1 * height;
  const dx = x1 - x0;
  const dy = y1 - y0;
  const length = Math.hypot(dx, dy);
  if (!Number.isFinite(length) || length <= 0.001) return null;
  const headLength = Math.min(length * ARROW_HEAD_MAX_RATIO, strokeWidthFor(width, height) * ARROW_HEAD_RATIO);
  const angle = Math.atan2(dy, dx);
  const left = angle + Math.PI - ARROW_HEAD_ANGLE;
  const right = angle + Math.PI + ARROW_HEAD_ANGLE;
  return [
    { x: x1, y: y1 },
    { x: x1 + Math.cos(left) * headLength, y: y1 + Math.sin(left) * headLength },
    { x: x1 + Math.cos(right) * headLength, y: y1 + Math.sin(right) * headLength },
  ];
}

/** renderAnnotations 需要的最小 2D 上下文接口（便于测试用假上下文验证绘制调用）。 */
export type AnnotationContext = Pick<
  CanvasRenderingContext2D,
  "save" | "restore" | "beginPath" | "moveTo" | "lineTo" | "strokeRect" | "stroke" | "lineWidth" | "strokeStyle" | "lineCap" | "lineJoin"
>;

/** 把一组形状画到 width×height 的画布上（坐标按归一化值换算成像素）。 */
export function renderAnnotations(
  context: AnnotationContext,
  shapes: readonly AnnotationShape[],
  width: number,
  height: number,
): void {
  if (shapes.length === 0 || width <= 0 || height <= 0) return;
  context.save();
  context.lineWidth = strokeWidthFor(width, height);
  context.lineCap = "round";
  context.lineJoin = "round";
  for (const shape of shapes) {
    context.strokeStyle = shape.color;
    if (shape.tool === "rect") {
      const x0 = clampUnit(shape.x0) * width;
      const y0 = clampUnit(shape.y0) * height;
      const x1 = clampUnit(shape.x1) * width;
      const y1 = clampUnit(shape.y1) * height;
      context.strokeRect(Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0));
      continue;
    }
    const head = arrowHeadPoints(shape, width, height);
    if (head === null) continue;
    context.beginPath();
    context.moveTo(clampUnit(shape.x0) * width, clampUnit(shape.y0) * height);
    context.lineTo(head[0].x, head[0].y);
    context.lineTo(head[1].x, head[1].y);
    context.moveTo(head[0].x, head[0].y);
    context.lineTo(head[2].x, head[2].y);
    context.stroke();
  }
  context.restore();
}

/**
 * 导出缩放系数：原图最长边超过 maxEdge 时按比例缩小，
 * 避免超大照片合成时占用过多内存。
 */
export function exportScale(width: number, height: number, maxEdge = 8192): number {
  const longest = Math.max(width, height);
  if (!Number.isFinite(longest) || longest <= 0) return 1;
  if (!Number.isFinite(maxEdge) || maxEdge <= 0) return 1;
  if (longest <= maxEdge) return 1;
  return maxEdge / longest;
}
