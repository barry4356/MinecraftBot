// Fetch a Microsoft/Minecraft Java access token for the bot.
// Usage:
//   1. npm install prismarine-auth
//   2. node get-token.js
//   3. Follow the link + code printed in the console, sign in, then copy the
//      printed accessToken into botTest1.py as the 'accessToken' option.
//
// Tokens are cached in ./auth-cache, so later runs reuse them until they expire.

const { Authflow } = require('prismarine-auth')

const CACHE_DIR = process.env.AUTH_CACHE_DIR || './auth-cache'
const PROFILE_NAME = process.env.AUTH_PROFILE || 'my-bot'

async function main() {
  const authflow = new Authflow(PROFILE_NAME, CACHE_DIR)

  const result = await authflow.getMinecraftJavaToken({ fetchProfile: true })
  const accessToken = result.accessToken || result.token

  console.log('')
  console.log('=== Token acquired ===')
  if (result.profile && result.profile.name) {
    console.log('Player:', result.profile.name)
  }
  if (result.expiresOn) {
    console.log('Expires:', new Date(result.expiresOn * 1000).toISOString())
  }
  console.log('accessToken:', accessToken)
  console.log('=======================')
}

main().catch((err) => {
  console.error('Failed to get token:', err)
  process.exit(1)
})
