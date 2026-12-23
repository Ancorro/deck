package dev.deck.app;

final class Tunnel {
    static { System.loadLibrary("deck_tunnel"); }
    static native int open(String hostKey) throws java.io.IOException;
}
