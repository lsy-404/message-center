import { readFileSync } from 'node:fs'
import { decode, getDuration, isSilk } from 'silk-wasm'

const silk = readFileSync(0)
const rate = 24000
const limit = Number(process.argv[2])
if (!isSilk(silk) || !Number.isSafeInteger(limit) || getDuration(silk) * rate * 2 > limit * 1000) {
  process.exit(1)
}
const { data } = await decode(silk, rate)
if (!data.length || data.length > limit) process.exit(1)
process.stdout.write(data)
