from javascript import require, On, Once, AsyncTask, once, off
mineflayer = require('mineflayer')

bot = mineflayer.createBot({
    'host': 'localhost',
    'port': 25565,
    'username': 'dunhambrad7@gmail.com',
    'auth': 'microsoft',
    'profilesFolder': './auth-cache',   # tokens are cached here
})

# The spawn event
once(bot, 'login')
bot.chat('I spawned')