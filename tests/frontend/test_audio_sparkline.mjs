import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const {
  dbfsToY,
  createAudioHistoryBuffer,
  summarizeSamples,
  buildSparklineGeometry,
} = require("../../src/ipcamera/delivery/static/audio-sparkline.js");

test("createAudioHistoryBuffer trims samples older than 30s and enforces maxSamples cap", () => {
  const buf = createAudioHistoryBuffer({ windowMs: 30000, maxSamples: 360 });
  buf.push("cam1", { tsMs: 0, rms: -60, peak: -55, threshold: -35, ambient: -65 });
  buf.push("cam1", { tsMs: 15000, rms: -50, peak: -45, threshold: -35, ambient: -64 });
  buf.push("cam1", { tsMs: 35000, rms: -40, peak: -35, threshold: -35, ambient: -63 });

  const retained = buf.getSamples("cam1", 35000);
  assert.equal(retained.length, 2);
  assert.equal(retained[0].tsMs, 15000);
  assert.equal(retained[1].tsMs, 35000);

  for (let i = 0; i < 400; i += 1) {
    buf.push("cam2", { tsMs: 10000 + i * 20, rms: -50 + (i % 10), peak: -40, threshold: -35 });
  }
  const capped = buf.getSamples("cam2", 18000);
  assert.equal(capped.length, 360);
  assert.equal(capped[0].tsMs, 10000 + 40 * 20);

  buf.clear("cam1");
  assert.equal(buf.getSamples("cam1", 35000).length, 0);
  assert.equal(buf.getSamples("cam2", 18000).length, 360);
});

test("summarizeSamples computes avg, peak, and above-threshold count", () => {
  assert.deepEqual(summarizeSamples([], -35), {
    count: 0,
    avgDbfs: null,
    peakDbfs: null,
    aboveCount: 0,
  });

  const samples = [
    { tsMs: 1000, rms: -60, peak: -55 },
    { tsMs: 2000, rms: -30, peak: -22 },
    { tsMs: 3000, rms: -35, peak: -28 },
  ];
  const summary = summarizeSamples(samples, -35);
  assert.equal(summary.count, 3);
  assert.equal(summary.avgDbfs, -41.7);
  assert.equal(summary.peakDbfs, -22);
  assert.equal(summary.aboveCount, 2);
});

test("dbfsToY clamps to [-90, 0] and maps top=0 bottom=-90", () => {
  assert.equal(dbfsToY(0, 76, 6, 6), 6);
  assert.equal(dbfsToY(-90, 76, 6, 6), 70);
  assert.equal(dbfsToY(-45, 76, 6, 6), 38);
  assert.equal(dbfsToY(10, 76, 6, 6), 6);
  assert.equal(dbfsToY(-120, 76, 6, 6), 70);
});

test("buildSparklineGeometry maps 30s timestamps into SVG polyline, area path, and threshold/ambient lines", () => {
  const nowMs = 30000;
  const samples = [
    { tsMs: nowMs - 15000, rms: -60, peak: -58 },
    { tsMs: nowMs, rms: -30, peak: -25 },
  ];
  const geo = buildSparklineGeometry(samples, {
    width: 360,
    height: 76,
    padTop: 6,
    padBottom: 6,
    padLeft: 28,
    padRight: 4,
    nowMs,
    windowMs: 30000,
    thresholdDbfs: -35,
    ambientDbfs: -62,
  });

  const points = geo.rmsPoints.split(" ");
  assert.equal(points.length, 2);
  assert.equal(points[0], `${28 + (356 - 28) / 2},${dbfsToY(-60, 76, 6, 6)}`);
  assert.equal(points[1], `356,${dbfsToY(-30, 76, 6, 6)}`);
  assert.ok(geo.areaPath.startsWith("M "));
  assert.ok(geo.areaPath.endsWith(" Z"));
  assert.equal(geo.thresholdY, dbfsToY(-35, 76, 6, 6));
  assert.equal(geo.ambientY, dbfsToY(-62, 76, 6, 6));
  assert.equal(geo.clipHeight, Math.max(0, geo.thresholdY - 6));
  assert.deepEqual(
    geo.gridLines.map((g) => g.dbfs),
    [-20, -40, -60],
  );
});
