/** Copies `text`, which `shown` renders. Without the Clipboard API (plain
 * http - the self-hosted default - or a denied permission) `shown` is selected
 * and copied the old way; when that fails too the answer is false, and the
 * selection is left for a copy by hand. A field selects its value itself: the
 * page's selection does not reach inside it. */
export async function copyText(text: string, shown: HTMLElement | null): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    if (!shown) return false;
    if (shown instanceof HTMLInputElement) shown.select();
    else window.getSelection()?.selectAllChildren(shown);
    try {
      return document.execCommand("copy");
    } catch {
      // Some browsers throw instead of returning false.
      return false;
    }
  }
}
