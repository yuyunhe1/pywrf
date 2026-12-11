<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { createLoginFlightScene } from '../visuals/loginFlightScene'

const canvas = ref()
let dispose
onMounted(() => { dispose = createLoginFlightScene(canvas.value) })
onBeforeUnmount(() => dispose?.())
</script>

<template>
  <div class="flight-scene" aria-hidden="true"><canvas ref="canvas"></canvas></div>
</template>

<style scoped>
.flight-scene { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
canvas { display: block; width: 100%; height: 100%; }
</style>
