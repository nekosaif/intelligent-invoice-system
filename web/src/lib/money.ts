// Money stays a decimal string end to end. Arithmetic checks use scaled BigInt, never JS numbers.
const DEC = /^-?\d+(?:\.\d+)?$/;

export const isDecimal = (s: string) => DEC.test(s);

interface Dec { v: bigint; s: number } // value = v / 10^s

function parse(s: string | null): Dec | null {
  if (s === null || !DEC.test(s)) return null;
  const [int, frac = ""] = s.replace("-", "").split(".") as [string, string?];
  const v = BigInt(int + frac);
  return { v: s.startsWith("-") ? -v : v, s: frac.length };
}

const at = (d: Dec, s: number) => d.v * 10n ** BigInt(s - d.s);
const abs = (v: bigint) => (v < 0n ? -v : v);

/** To 2 places, half away from zero, as a string. */
function round2(d: Dec): string {
  let v = d.s <= 2 ? at(d, 2) : d.v / 10n ** BigInt(d.s - 2);
  if (d.s > 2) {
    const rest = abs(d.v) % 10n ** BigInt(d.s - 2);
    if (rest * 2n >= 10n ** BigInt(d.s - 2)) v += d.v < 0n ? -1n : 1n;
  }
  const digits = abs(v).toString().padStart(3, "0");
  return `${v < 0n ? "-" : ""}${digits.slice(0, -2)}.${digits.slice(-2)}`;
}

/** Spec §8 line_amount_mismatch: |quantity × unit_price − amount| > 0.02. Null when it holds or cannot be checked. */
export function lineCheck(quantity: string | null, unitPrice: string | null, amount: string | null): { expected: string } | null {
  const q = parse(quantity), p = parse(unitPrice), a = parse(amount);
  if (!q || !p || !a) return null;
  const prod: Dec = { v: q.v * p.v, s: q.s + p.s };
  const s = Math.max(prod.s, a.s, 2);
  return abs(at(prod, s) - at(a, s)) > at({ v: 2n, s: 2 }, s) ? { expected: round2(prod) } : null;
}

/** Exact sum to 2 places; skips nulls and non-decimals. Null when nothing could be added. */
export function sumAmounts(values: (string | null)[]): string | null {
  const ds = values.map(parse).filter((d): d is Dec => d !== null);
  if (!ds.length) return null;
  const s = Math.max(2, ...ds.map((d) => d.s));
  return round2({ v: ds.reduce((acc, d) => acc + at(d, s), 0n), s });
}

/** b − a, exact, to 2 places with a sign ("+36.00", "-0.50", "0.00"); null when either is not a decimal. */
export function diffAmounts(a: string | null, b: string | null): string | null {
  const x = parse(a), y = parse(b);
  if (!x || !y) return null;
  const s = Math.max(x.s, y.s, 2);
  const d = round2({ v: at(y, s) - at(x, s), s });
  return d.startsWith("-") || d === "0.00" ? d : `+${d}`;
}

/** Display only, never rounded (R46): the API string's own decimals, at least two. Intl formats the
 *  decimal string exactly, with no float in between. */
export function fmtMoney(s: string | null): string {
  if (s === null || !DEC.test(s)) return s ?? "";
  const places = Math.max(2, s.split(".")[1]?.length ?? 0);
  return new Intl.NumberFormat("en-GB", { minimumFractionDigits: places, maximumFractionDigits: places }).format(s as Intl.StringNumericLiteral);
}
