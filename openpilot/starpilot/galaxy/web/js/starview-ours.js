// fork: StarView's star after the name of a setting that is ours (solid) or that we changed (hollow); tap = how.
// The rows say so themselves: `ours` {kind, note}, from starpilot/system/starview/ours.py.
const STAR = "M54,22 L62,44 L86,46 L67,61 L73,84 L54,72 L35,84 L41,61 L22,46 L46,44 Z"   // the app's logo
export const oursTitle = ours => ours?.kind === "added" ? "Added by us" : "Changed by us"

export function showOurs(anchor, ours) {
  document.querySelector(".gx-ours-note")?.remove()
  const box = document.createElement("div")
  box.className = "gx-ours-note gx-alpha-why gx-popover"   // Galaxy's own look for the lock's explanation
  box.setAttribute("popover", "auto")                      // closes by itself on a tap outside or Escape
  box.setAttribute("role", "note")
  const title = document.createElement("strong"), text = document.createElement("p")
  title.textContent = oursTitle(ours)
  text.textContent = ours.note
  text.style.marginBottom = "0"
  box.append(title, text)
  document.body.append(box)
  box.addEventListener("toggle", event => { if (event.newState === "closed") box.remove() })
  box.showPopover?.()
  const at = anchor.getBoundingClientRect(), size = box.getBoundingClientRect()
  const width = Math.min(300, window.innerWidth - 16)
  box.style.width = width + "px"
  box.style.left = Math.max(8, Math.min(at.left, window.innerWidth - width - 8)) + "px"
  const height = box.getBoundingClientRect().height || size.height
  box.style.top = (at.bottom + 8 + height <= window.innerHeight - 8 ? at.bottom + 8 : Math.max(8, at.top - height - 8)) + "px"
  window.addEventListener("scroll", () => box.remove(), { capture: true, once: true })
}

export const OursStar = {
  name: "OursStar",
  props: { ours: { type: Object, default: null }, label: { type: String, default: "" } },
  data: () => ({ STAR }),
  computed: { title() { return oursTitle(this.ours) }, hollow() { return this.ours?.kind !== "added" } },
  methods: {
    show(event) { showOurs(event.currentTarget, this.ours) },
    light() { return document.documentElement.dataset.theme === "light" },   // the app's green is too pale on white
  },
  template: `<button v-if="ours" type="button" :aria-label="label + ': ' + title" :title="title + '. ' + ours.note"
    style="display:inline-flex;margin:-12px -10px -12px 0;padding:10px;border:0;background:none;cursor:help;vertical-align:-3px"
    :style="{ color: light() ? '#14804a' : '#6fe3a1' }" @click="show"><svg viewBox="18 18 72 72" width="17" height="17"
      aria-hidden="true"><path :d="STAR" stroke="currentColor" stroke-linejoin="round" :fill="hollow ? 'none' : 'currentColor'"
      :stroke-width="hollow ? 7 : 3" /></svg></button>`,
}
