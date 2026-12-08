import { businessToday } from "./businessDate";

test("uses the Rome business date across midnight and daylight saving time", () => {
  expect(businessToday(new Date("2026-12-07T23:30:00Z"))).toBe("2026-12-08");
  expect(businessToday(new Date("2026-07-07T22:30:00Z"))).toBe("2026-07-08");
  expect(businessToday(new Date("2026-12-08T22:30:00Z"))).toBe("2026-12-08");
});
