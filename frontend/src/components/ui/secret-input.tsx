"use client";

import * as React from "react";
import { useTranslations } from "next-intl";

import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

/**
 * HRP-1135: a field for an API key or another secret that is not the
 * user's own password. A `type="password"` field makes the browser read the
 * page as a login form: it filled the saved password into the key field and
 * the saved login into whatever text field came before it (the header
 * search, a model name). This is a plain text field that password managers
 * are told to leave alone, masked by CSS so the key is not shown on screen.
 *
 * The mask is the non-standard `-webkit-text-security`. Where a browser
 * lacks it, the field turns into a password field marked as a new password
 * once mounted - a visible key is worse than a login the browser offers.
 * It starts as text on every render path, and it starts empty, so nothing
 * is shown before the switch.
 */
function SecretInput({
  className,
  ...props
}: Omit<React.ComponentProps<typeof Input>, "type">) {
  const t = useTranslations("common");
  const [masked, setMasked] = React.useState(true);
  React.useEffect(() => {
    setMasked(
      typeof CSS !== "undefined" &&
        typeof CSS.supports === "function" &&
        CSS.supports("-webkit-text-security", "disc"),
    );
  }, []);
  return (
    <Input
      type={masked ? "text" : "password"}
      autoComplete={masked ? "off" : "new-password"}
      autoCapitalize="off"
      autoCorrect="off"
      spellCheck={false}
      data-1p-ignore
      data-lpignore="true"
      data-bwignore
      aria-description={t("hiddenValue")}
      className={cn("[-webkit-text-security:disc]", className)}
      {...props}
    />
  );
}

export { SecretInput };
