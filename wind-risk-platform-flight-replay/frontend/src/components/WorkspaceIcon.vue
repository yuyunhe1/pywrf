<script setup>
defineProps({ name: String })

const paths = {
  flight: ['M12 3 21 20l-9-5-9 5L12 3Z', 'M12 3v12'],
  planning: ['M5 5h8M5 9h5M5 13h3', 'M14 20h6v-6', 'M10 20l10-10', 'M3 3h14v5M3 3v18h4'],
  decision: ['M12 3 3 7v5c0 5 9 9 9 9s9-4 9-9V7l-9-4Z', 'm8 12 3 3 5-6'],
  weather: ['M3 8h12a3 3 0 1 0-3-3', 'M3 12h16', 'M3 16h9a3 3 0 1 1-3 3'],
  'wind-speed': ['M3 8h12a3 3 0 1 0-3-3', 'M3 12h18', 'M3 16h10a3 3 0 1 1-3 3'],
  'wind-peak': ['M4.5 18a9 9 0 1 1 15 0', 'M5 18h14M12 12l5-5', 'M12 4v2M5.5 7.5 7 9M18.5 7.5 17 9'],
  crosshair: ['M12 4a8 8 0 1 0 0 16 8 8 0 1 0 0-16', 'M12 1v6m0 10v6M1 12h6m10 0h6', 'M12 10a2 2 0 1 0 0 4 2 2 0 1 0 0-4'],
  compass: ['M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18', 'm16 8-2.5 5.5L8 16l2.5-5.5L16 8Z'],
  coverage: ['M10 3.2A9 9 0 1 0 20.8 14H10V3.2Z', 'M14 3.2V10h6.8A9 9 0 0 0 14 3.2Z'],
  'wind-shear': ['M3 6h17m-3-3 3 3-3 3', 'M21 18H4m3-3-3 3 3 3', 'm13 10-3 4h4'],
  'route-distance': ['M5 3a2 2 0 1 0 0 4 2 2 0 1 0 0-4', 'M19 17a2 2 0 1 0 0 4 2 2 0 1 0 0-4', 'M7 5h8a4 4 0 0 1 0 8H9a3 3 0 0 0 0 6h8'],
  'flight-time': ['M12 5a8 8 0 1 0 0 16 8 8 0 1 0 0-16', 'M12 9v4l3 2', 'M9 2h6M12 2v3M18 5l2-2'],
  specified: ['M5 4h14v16H5V4Z', 'M8 2v4M16 2v4M5 9h14', 'm9 14 2 2 4-4'],
  recommended: ['M12 3a9 9 0 1 0 9 9', 'M12 7v5l3 2', 'm18 2 1 3 3 1-3 1-1 3-1-3-3-1 3-1 1-3Z'],
  history: ['M3 11a9 9 0 1 1 2 7', 'M3 5v6h6', 'm11 8 5 4-5 4V8Z'],
  settings: ['M4 6h16M4 12h16M4 18h16', 'M8 3v6M16 9v6M10 15v6'],
  layout: ['M3 4h18v16H3V4Z', 'M8 4v16M16 4v16'],
  book: ['M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14', 'M5 9q2-.5 4 .3M15 9.3q2-.8 4-.3'],
  logout: ['M11 4H4v16h7', 'M10 12h11m-4-4 4 4-4 4'],
  'data-source': ['M3 6a9 3 0 1 0 18 0 9 3 0 1 0-18 0', 'M3 6v12a9 3 0 0 0 18 0V6', 'M3 12a9 3 0 0 0 18 0'],
  location: ['M20 10c0 5-8 11-8 11S4 15 4 10a8 8 0 1 1 16 0Z', 'M12 7a3 3 0 1 0 0 6 3 3 0 1 0 0-6'],
  distribution: ['M3 3v18h18', 'M7 17v-4h3v4M12 17V8h3v9M17 17V5h3v12'],
  'route-search': ['M4 4h9M4 8h6M4 12h4', 'M3 3h13v4M3 3v18h8', 'M15 9a6 6 0 1 0 0 12 6 6 0 1 0 0-12', 'm19.2 19.2 3 3'],
  'wind-analysis': ['M3 3v18h18', 'm6 15 4-4 4 3 6-7', 'M4 7h6a2 2 0 1 0-2-2'],
  arrow: ['M4 12h16m-6-6 6 6-6 6'],
}
</script>

<template>
  <svg class="workspace-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path v-for="(path, index) in paths[name] || paths.flight" :key="index" :d="path" /></svg>
</template>
