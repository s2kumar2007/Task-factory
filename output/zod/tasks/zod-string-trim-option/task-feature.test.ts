import { describe, expect, test } from "vitest";
import * as z from "zod/v4";

describe("string trim option", () => {
  test("z.string({ trim: true }) trims leading and trailing whitespace", () => {
    const schema = z.string({ trim: true });
    const result = schema.parse("  hello world  ");
    expect(result).toBe("hello world");
  });

  test("z.string({ trim: true }) works with validation checks (e.g. min length)", () => {
    const schema = z.string({ trim: true }).min(5);
    const result = schema.parse("  hello  ");
    expect(result).toBe("hello");
  });

  test("z.coerce.string({ trim: true }) trims coerced strings", () => {
    const schema = z.coerce.string({ trim: true });
    const result = schema.parse(12345);
    expect(result).toBe("12345");
  });

  test("z.string({ trim: true }) fails validation if trimmed string violates constraints", () => {
    const schema = z.string({ trim: true }).min(5);
    const result = schema.safeParse("  abc  ");
    expect(result.success).toBe(false);
  });
});
