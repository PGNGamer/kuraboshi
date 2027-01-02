// How a network drive gets connected is different on each system. The rest of the app doesn't notice.
'use strict';
module.exports = require(process.platform === 'darwin' ? './drives-mac' : './drives-linux');
