const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

test('OpenCode sampling refreshes between requests and skips reasoning models', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'deck-routing-'));
  const previous = process.env.DECK_SAMPLING;
  process.env.DECK_SAMPLING = path.join(dir, 'settings.json');
  try {
    const source = fs.readFileSync(path.join(__dirname, '../deploy/agents/opencode-sampling.js'), 'utf8');
    const { DeckSampling } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
    const hook = (await DeckSampling())['chat.params'];
    fs.writeFileSync(process.env.DECK_SAMPLING, JSON.stringify({ sampling: { build: { temperature: 0.4, top_p: 0.9, top_k: 40 } } }));
    const reasoning = { options: { reasoning: { effort: 'high' } } };
    await hook({ agent: 'build', model: { providerID: 'openrouter', id: 'test', capabilities: { temperature: false } } }, reasoning);
    assert.deepEqual(reasoning.options.reasoning, { effort: 'high' });
    assert.equal(reasoning.temperature, undefined);
    const other = { options: {} };
    await hook({ agent: 'build', model: { providerID: 'anthropic', id: 'sonnet', capabilities: { temperature: true } } }, other);
    assert.deepEqual(other, { options: {}, temperature: 0.4, topP: 0.9, topK: 40 });
    fs.writeFileSync(process.env.DECK_SAMPLING, '{}');
    const cleared = { options: {} };
    await hook({ agent: 'build', model: { providerID: 'anthropic', id: 'sonnet', capabilities: { temperature: true } } }, cleared);
    assert.deepEqual(cleared.options, {});
  } finally {
    if (previous === undefined) delete process.env.DECK_SAMPLING;
    else process.env.DECK_SAMPLING = previous;
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
