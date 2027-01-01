// A native stand-in for ui/select: Base UI's popup needs a layout jsdom does
// not have. The trigger keeps its testid and doubles as the blank row.

export const Select = (p: {
  children: React.ReactNode;
  value?: string;
  onValueChange?: (v: string) => void;
}) => (
  <select value={p.value} onChange={(e) => p.onValueChange?.(e.target.value)}>
    {p.children}
  </select>
);
export const SelectTrigger = (p: { "data-testid"?: string }) => (
  <option value="" data-testid={p["data-testid"]} />
);
export const SelectValue = () => null;
export const SelectContent = (p: { children: React.ReactNode }) => <>{p.children}</>;
export const SelectItem = (p: { value: string; children: React.ReactNode }) => (
  <option value={p.value}>{p.value}</option>
);
