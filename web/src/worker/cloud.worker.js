// The cloud Worker: the thin shell around handler.js, which holds all the logic so Node can test it.
// Started by client.js as a module Worker; it answers each message with one, transferring the fresh buffers.
import { createHandler } from './handler.js';

const handle = createHandler();

self.onmessage = (event) => {
  const { message, transfer } = handle(event.data);
  self.postMessage(message, transfer);
};
