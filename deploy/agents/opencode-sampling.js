import { readFileSync } from "node:fs"

const read = (file, empty) => {
  try {
    return JSON.parse(readFileSync(file, "utf8"))
  } catch {
    return empty
  }
}

export const DeckSampling = async () => ({
  "chat.params": async (input, output) => {
    const settings = read(process.env.DECK_SAMPLING, {})
    const s = (settings.sampling || {})[input.agent]
    if (!s || !input.model.capabilities?.temperature) return
    if (read(process.env.DECK_SAMPLING_SKIP, []).includes(`${input.model.providerID}/${input.model.id}`)) return
    if (s.temperature != null) output.temperature = s.temperature
    if (s.top_p != null) output.topP = s.top_p
    if (s.top_k != null) output.topK = s.top_k
  },
})
