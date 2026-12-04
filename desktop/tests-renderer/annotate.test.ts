import test from "node:test";
import assert from "node:assert/strict";

import {
  ANNOTATION_COLORS,
  ANNOTATION_TOOLS,
  DEFAULT_ANNOTATION_COLOR,
  MIN_SHAPE_SPAN,
  arrowHeadPoints,
  clampUnit,
  exportScale,
  isAnnotationUndoShortcut,
  isMeaningfulShape,
  normalizeShape,
  renderAnnotations,
  undoLastShape,
  strokeWidthFor,
  type AnnotationContext,
  type AnnotationShape,
} from "../src/renderer/preview/annotate.ts";

/** 记录绘制调用的假 2D 上下文：只实现 renderAnnotations 用到的那部分接口。 */
function createFakeContext() {
  const calls: string[] = [];
  const context = {
    lineWidth: 0,
    strokeStyle: "",
    lineCap: "butt" as CanvasLineCap,
    lineJoin: "miter" as CanvasLineJoin,
    save() {
      calls.push("save");
    },
    restore() {
      calls.push("restore");
    },
    beginPath() {
      calls.push("beginPath");
    },
    moveTo(x: number, y: number) {
      calls.push("moveTo(" + x.toFixed(3) + "," + y.toFixed(3) + ")");
    },
    lineTo(x: number, y: number) {
      calls.push("lineTo(" + x.toFixed(3) + "," + y.toFixed(3) + ")");
    },
    strokeRect(x: number, y: number, width: number, height: number) {
      calls.push("strokeRect(" + x.toFixed(3) + "," + y.toFixed(3) + "," + width.toFixed(3) + "," + height.toFixed(3) + ")");
    },
    stroke() {
      calls.push("stroke");
    },
  };
  return { context: context as unknown as AnnotationContext, calls, raw: context };
}

function shape(overrides: Partial<AnnotationShape> = {}): AnnotationShape {
  return { tool: "arrow", color: "#e5484d", x0: 0.1, y0: 0.2, x1: 0.6, y1: 0.7, ...overrides };
}

test("clampUnit 夹到 0..1，非有限值归零", () => {
  assert.equal(clampUnit(-0.4), 0);
  assert.equal(clampUnit(0), 0);
  assert.equal(clampUnit(0.5), 0.5);
  assert.equal(clampUnit(1), 1);
  assert.equal(clampUnit(3), 1);
  assert.equal(clampUnit(Number.NaN), 0);
  assert.equal(clampUnit(Number.POSITIVE_INFINITY), 0);
  assert.equal(clampUnit(Number.NEGATIVE_INFINITY), 0);
});

test("normalizeShape 对画框按最小/最大值排序并夹紧", () => {
  const normalized = normalizeShape(shape({ tool: "rect", x0: 0.8, y0: 0.9, x1: 0.2, y1: 0.1 }));
  assert.deepEqual(
    { x0: normalized.x0, y0: normalized.y0, x1: normalized.x1, y1: normalized.y1 },
    { x0: 0.2, y0: 0.1, x1: 0.8, y1: 0.9 },
  );
  const clamped = normalizeShape(shape({ tool: "rect", x0: -0.5, y0: 2, x1: 0.5, y1: -3 }));
  assert.deepEqual(
    { x0: clamped.x0, y0: clamped.y0, x1: clamped.x1, y1: clamped.y1 },
    { x0: 0, y0: 0, x1: 0.5, y1: 1 },
  );
});

test("normalizeShape 对箭头保留起止方向", () => {
  const normalized = normalizeShape(shape({ tool: "arrow", x0: 0.8, y0: 0.9, x1: 0.2, y1: 0.1 }));
  assert.deepEqual(
    { x0: normalized.x0, y0: normalized.y0, x1: normalized.x1, y1: normalized.y1 },
    { x0: 0.8, y0: 0.9, x1: 0.2, y1: 0.1 },
  );
});

test("isMeaningfulShape 丢弃误点与抖动", () => {
  assert.equal(isMeaningfulShape(shape({ x0: 0.5, y0: 0.5, x1: 0.5, y1: 0.5 })), false);
  assert.equal(isMeaningfulShape(shape({ x0: 0.5, y0: 0.5, x1: 0.5 + MIN_SHAPE_SPAN * 0.5, y1: 0.5 })), false);
  assert.equal(isMeaningfulShape(shape({ x0: 0.5, y0: 0.5, x1: 0.5 + MIN_SHAPE_SPAN, y1: 0.5 })), true);
  assert.equal(isMeaningfulShape(shape({ x0: 0.5, y0: 0.5, x1: 0.5, y1: 0.5 + MIN_SHAPE_SPAN })), true);
  assert.equal(isMeaningfulShape(shape({ x0: Number.NaN, y0: 0.5, x1: 0.5, y1: 0.5 })), false);
});

test("strokeWidthFor 按较长边缩放并保证最小可见宽度", () => {
  assert.equal(strokeWidthFor(1000, 500), 5);
  assert.equal(strokeWidthFor(2000, 1000), 10);
  // 小图按比例只有 0.5px，回退到 1.5px 保证可见。
  assert.equal(strokeWidthFor(100, 80), 1.5);
  assert.equal(strokeWidthFor(0, 0), 1.5);
  assert.equal(strokeWidthFor(Number.NaN, 100), 1.5);
});

test("arrowHeadPoints 箭尖落在终点、两翼对称", () => {
  const head = arrowHeadPoints(shape({ x0: 0, y0: 0.5, x1: 1, y1: 0.5 }), 1000, 1000);
  assert.ok(head !== null);
  const [tip, left, right] = head;
  assert.equal(tip.x, 1000);
  assert.equal(tip.y, 500);
  const leftLength = Math.hypot(left.x - tip.x, left.y - tip.y);
  const rightLength = Math.hypot(right.x - tip.x, right.y - tip.y);
  assert.ok(Math.abs(leftLength - rightLength) < 1e-9);
  // 水平箭头：两翼在 x 轴上方/下方对称，且都从箭尖往回收。
  assert.ok(Math.abs(left.y - 500 + (right.y - 500)) < 1e-9);
  assert.ok(left.x < tip.x && right.x < tip.x);
});

test("arrowHeadPoints 零长度返回 null", () => {
  assert.equal(arrowHeadPoints(shape({ x0: 0.5, y0: 0.5, x1: 0.5, y1: 0.5 }), 1000, 1000), null);
  assert.equal(arrowHeadPoints(shape({ x0: 0.5, y0: 0.5, x1: 0.5, y1: 0.5 }), 0, 0), null);
});

test("renderAnnotations 空列表或无效尺寸不绘制", () => {
  const empty = createFakeContext();
  renderAnnotations(empty.context, [], 1000, 1000);
  assert.deepEqual(empty.calls, []);

  const invalidSize = createFakeContext();
  renderAnnotations(invalidSize.context, [shape()], 0, 1000);
  assert.deepEqual(invalidSize.calls, []);
});

test("renderAnnotations 画框使用 strokeRect 并先 save 后 restore", () => {
  const { context, calls, raw } = createFakeContext();
  renderAnnotations(context, [shape({ tool: "rect", color: "#2563eb", x0: 0.2, y0: 0.1, x1: 0.6, y1: 0.5 })], 1000, 800);
  assert.equal(calls[0], "save");
  assert.equal(calls[calls.length - 1], "restore");
  assert.deepEqual(calls.slice(1, -1), ["strokeRect(200.000,80.000,400.000,320.000)"]);
  assert.equal(raw.lineWidth, 5);
  assert.equal(raw.strokeStyle, "#2563eb");
  assert.equal(raw.lineCap, "round");
  assert.equal(raw.lineJoin, "round");
});

test("renderAnnotations 箭头画杆和两翼共 4 条线后 stroke", () => {
  const { context, calls } = createFakeContext();
  renderAnnotations(context, [shape({ x0: 0.1, y0: 0.5, x1: 0.9, y1: 0.5 })], 1000, 1000);
  assert.deepEqual(
    calls.filter((call) => call.startsWith("moveTo") || call.startsWith("lineTo") || call === "stroke" || call === "beginPath"),
    ["beginPath", "moveTo(100.000,500.000)", "lineTo(900.000,500.000)", "lineTo(877.173,510.194)", "moveTo(900.000,500.000)", "lineTo(877.173,489.806)", "stroke"],
  );
});

test("renderAnnotations 按顺序绘制多个形状并沿用各自颜色", () => {
  const { context, calls, raw } = createFakeContext();
  renderAnnotations(
    context,
    [
      shape({ tool: "rect", color: "#16a34a", x0: 0, y0: 0, x1: 0.5, y1: 0.5 }),
      shape({ tool: "arrow", color: "#f59e0b", x0: 0, y0: 1, x1: 1, y1: 0 }),
    ],
    100,
    100,
  );
  assert.equal(calls[0], "save");
  assert.equal(calls[calls.length - 1], "restore");
  assert.equal(raw.strokeStyle, "#f59e0b");
  assert.equal(calls.filter((call) => call === "stroke").length, 1);
  assert.equal(calls.filter((call) => call.startsWith("strokeRect")).length, 1);
});

test("颜色表是 6 个基础色且互不重复", () => {
  assert.equal(ANNOTATION_COLORS.length, 6);
  assert.equal(new Set(ANNOTATION_COLORS.map((color) => color.id)).size, 6);
  assert.equal(new Set(ANNOTATION_COLORS.map((color) => color.value)).size, 6);
  for (const color of ANNOTATION_COLORS) {
    assert.match(color.value, /^#[0-9a-f]{6}$/i);
    assert.ok(color.label.length > 0);
  }
  assert.equal(DEFAULT_ANNOTATION_COLOR, ANNOTATION_COLORS[0].value);
});

test("工具表只有箭头与画框", () => {
  assert.deepEqual(
    ANNOTATION_TOOLS.map((tool) => tool.id),
    ["arrow", "rect"],
  );
});

test("undoLastShape 只撤销最后一条且不修改原数组", () => {
  const first = shape({ color: "#e5484d" });
  const second = shape({ tool: "rect", color: "#2563eb" });
  const shapes = [first, second];
  assert.deepEqual(undoLastShape(shapes), [first]);
  assert.deepEqual(shapes, [first, second]);
  assert.deepEqual(undoLastShape([]), []);
  assert.equal(undoLastShape([first]).length, 0);
});

test("isAnnotationUndoShortcut 识别 ⌘Z / Ctrl+Z 并排除 Shift/Alt", () => {
  const base = { key: "z", metaKey: false, ctrlKey: false, shiftKey: false, altKey: false };
  assert.equal(isAnnotationUndoShortcut(base), false);
  assert.equal(isAnnotationUndoShortcut({ ...base, metaKey: true }), true);
  assert.equal(isAnnotationUndoShortcut({ ...base, ctrlKey: true }), true);
  assert.equal(isAnnotationUndoShortcut({ ...base, key: "Z", metaKey: true }), true);
  assert.equal(isAnnotationUndoShortcut({ ...base, metaKey: true, shiftKey: true }), false);
  assert.equal(isAnnotationUndoShortcut({ ...base, metaKey: true, altKey: true }), false);
  assert.equal(isAnnotationUndoShortcut({ ...base, key: "y", metaKey: true }), false);
});

test("exportScale 只在最长边超过上限时等比缩小", () => {
  assert.equal(exportScale(4000, 3000), 1);
  assert.equal(exportScale(8192, 4000), 1);
  assert.equal(exportScale(16384, 8192), 0.5);
  assert.ok(Math.abs(exportScale(10000, 5000) - 8192 / 10000) < 1e-12);
  assert.equal(exportScale(0, 0), 1);
  assert.equal(exportScale(Number.NaN, 100), 1);
  assert.equal(exportScale(20000, 10000, 0), 1);
  assert.equal(exportScale(20000, 10000, 4096), 4096 / 20000);
});
