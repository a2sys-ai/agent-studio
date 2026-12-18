import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { statSync } from 'node:fs'
import path from 'node:path'
import { searchForWorkspaceRoot } from 'vite'
import { defineConfig } from 'vitest/config'
import { BaseSequencer, type TestSpecification } from 'vitest/node'

/**
 * vitest shards by file count, but test time sits in a few large files, so balance by file size.
 * Ties sort by path so every shard computes the same split.
 */
class SizeBalancedSequencer extends BaseSequencer {
  async shard(files: TestSpecification[]): Promise<TestSpecification[]> {
    const { index, count } = this.ctx.config.shard!
    const loads = Array<number>(count).fill(0)
    const sized = files
      .map((spec) => ({ spec, size: statSync(spec.moduleId).size }))
      .sort((a, b) => b.size - a.size || (a.spec.moduleId < b.spec.moduleId ? -1 : 1))
    const picked: TestSpecification[] = []
    for (const { spec, size } of sized) {
      const lightest = loads.indexOf(Math.min(...loads))
      loads[lightest] += size
      if (lightest === index - 1) picked.push(spec)
    }
    return picked
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    // The user guide reads its pages from docs/guide at the repository root, outside this package.
    fs: {
      allow: [searchForWorkspaceRoot(process.cwd()), path.resolve(__dirname, '../docs/guide')],
    },
    // Production serves the SPA and API from one origin, so the API client keeps relative paths.
    proxy: {
      // ws: the web terminal uses WebSocket.
      '/api': { target: 'http://127.0.0.1:8000', ws: true },
      '/healthz': 'http://127.0.0.1:8000',
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts',
    // CI runs tests on one shared worker, 3-7x slower than local, so the 5s default is too short.
    testTimeout: 20000,
    sequence: { sequencer: SizeBalancedSequencer },
  },
})
