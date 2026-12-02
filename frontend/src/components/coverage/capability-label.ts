import { useMemo } from "react";
import { useTranslations } from "next-intl";

import type { Primitive } from "@/lib/api/work";

/** A capability's name in the interface language; the code never reaches
 * the screen unless the catalog does not know it. */
export function useCapabilityLabel(primitives: Primitive[]): (code: string) => string {
  const tRef = useTranslations("reference");
  return useMemo(() => {
    const byCode = new Map(primitives.map((p) => [p.code, p.i18n_key]));
    return (code: string) => {
      const key = byCode.get(code);
      return key ? tRef(`primitive.${key}.label`) : code;
    };
  }, [primitives, tRef]);
}
