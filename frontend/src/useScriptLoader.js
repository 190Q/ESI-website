import { useEffect } from 'react'

const bootstrapScripts = ['data-cache.js', 'toast.js', 'popup.js']
const dashboardScripts = [
  'activity_prefetch.js',
  'purify.min.js',
  'html2canvas.min.js',
  'jszip.min.js',
  'download-views.js',
  'auth-gate.js',
  'app.js',
  'applications.js',
  'themes.js',
  'graph-shared.js',
  'custom-select.js',
  'player.js',
  'guild.js',
  'bot.js',
  'inactivity.js',
  'promotions.js',
  'guild-health.js',
  'events.js',
  'events-public.js',
  'quest-art.js',
  'quests.js',
  'shop.js',
  'shop-admin.js',
  'quests-admin.js',
  'guild-info.js',
  'creator-studio.js',
  'pinned-banner.js',
  'legal.js',
]

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = src
    script.onload = resolve
    script.onerror = () => reject(new Error(`Could not load ${src}`))
    document.body.appendChild(script)
  })
}

export default function useScriptLoader() {
  useEffect(() => {
    // Fetch concurrently while preserving execution order and stopping on a missing script.
    for (const name of [...bootstrapScripts, ...dashboardScripts]) {
      const link = document.createElement('link')
      link.rel = 'preload'
      link.as = 'script'
      link.href = `/js/${name}`
      document.head.appendChild(link)
    }

    ;(async () => {
      for (const name of bootstrapScripts) {
        await loadScript(`/js/${name}`)
      }

      window.aspectsDataPromise = window.DataCache.cachedFetch('/api/guild/aspects')
        .then(function (result) { window.aspectsData = result.data })
        .catch(function () { window.aspectsData = { total_aspects: 0, members: {} } })

      window.esiPointsDataPromise = window.DataCache.cachedFetch('/api/guild/points')
        .then(function (result) { window.esiPointsData = result.data })
        .catch(function () { window.esiPointsData = { available: false } })

      for (const name of dashboardScripts) {
        await loadScript(`/js/${name}`)
      }
    })().catch(error => console.error('Dashboard startup failed', error))
  }, [])
}
