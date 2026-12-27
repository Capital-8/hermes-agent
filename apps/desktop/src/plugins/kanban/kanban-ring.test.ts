import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { expect, it } from 'vitest'

const css = (path: string) => readFileSync(join(process.cwd(), path), 'utf8')

// Animating anything else (the gradient's angle, before) repaints every running card on every frame.
it('turns the running ring with properties the compositor animates alone', () => {
  const [, frames] = css('src/plugins/kanban/kanban.css').match(/@keyframes kanban-arc-spin \{([\s\S]*?\})\s*\}/)!
  const animated = [...frames.matchAll(/^\s*([\w-]+):/gm)].map(match => match[1])

  expect(animated.length).toBeGreaterThan(0)
  expect(animated.filter(property => property !== 'transform' && property !== 'opacity')).toEqual([])
})
