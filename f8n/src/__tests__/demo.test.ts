import { beforeEach, describe, expect, it } from "vitest";
import { DEMO_BLOCKS, blockSpecFor } from "../lib/demo/blocks";
import { DemoApiError, handleDemoRequest } from "../lib/demo/router";
import { evaluateReadiness, resetDemoData } from "../lib/demo/store";

describe("Demo blocks registry", () => {
  it("exposes agent and safety blocks alongside core blocks", () => {
    const types = new Set(DEMO_BLOCKS.map((b) => b.type));
    expect(types.has("agent.llm_trader")).toBe(true);
    expect(types.has("agent.market_analyst")).toBe(true);
    expect(types.has("agent.sentiment_analyst")).toBe(true);
    expect(types.has("agent.coordinator")).toBe(true);
    expect(types.has("safety.risk_guard")).toBe(true);
    expect(types.has("safety.cooldown")).toBe(true);
    expect(blockSpecFor("safety.risk_guard")?.category).toBe("safety");
  });
});

describe("Demo REST router & readiness", () => {
  beforeEach(() => {
    resetDemoData();
  });

  it("serves strategies, backtests, readiness, and leaderboard", () => {
    const blocks = handleDemoRequest("get", "/blocks/", undefined);
    expect(blocks.status).toBe(200);
    expect((blocks.data as unknown[]).length).toBeGreaterThanOrEqual(12);

    const strategies = handleDemoRequest("get", "/strategies", undefined).data as Array<{ id: number }>;
    expect(strategies.length).toBeGreaterThanOrEqual(3);

    const readiness = handleDemoRequest("get", `/paper-sessions/readiness/${strategies[0].id}`, undefined);
    expect(readiness.status).toBe(200);
    expect((readiness.data as { checks: unknown[] }).checks.length).toBe(5);

    const board = handleDemoRequest("get", "/leaderboard", undefined);
    expect(board.status).toBe(200);
    expect((board.data as unknown[]).length).toBeGreaterThanOrEqual(2);
  });

  it("evaluates readiness and throws 404 for missing strategy", () => {
    expect(evaluateReadiness(999999)).toBeUndefined();
    expect(() => handleDemoRequest("get", "/strategies/999999", undefined)).toThrow(DemoApiError);
  });
});
