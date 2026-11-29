/**
 * Keeps a virtualised product list painted when the shopper comes back to it.
 *
 * Nov 2026 bug: tap a product while the Shop grid is still scrolling, press
 * Back, and the grid was EMPTY until the next scroll. The list's final
 * "scroll ended" event arrives ~100 ms after the last scroll; if the product
 * page already covers the list by then, the hidden list reports offset 0, so
 * the list re-renders the rows from the top of the catalogue while the real
 * scroll position stays deep down — none of the rendered rows are on
 * screen. On return no scroll event fires, so the list never corrects.
 *
 * Fix: ignore scroll reports from a hidden list (not focused, or zero
 * height), and on focus replay one scroll at the list's real position, plus
 * once more after the stale update has landed. The scroll position itself is
 * never changed.
 *
 * Usage: const { listRef, onScroll } = useListWindowRestore();
 *        <FlatList ref={listRef} onScroll={onScroll} scrollEventThrottle={32} … />
 */
import { useCallback, useRef } from "react";
import { FlatList, NativeScrollEvent, NativeSyntheticEvent, Platform } from "react-native";
import { useFocusEffect } from "expo-router";

const SECOND_REPLAY_MS = 220;

export function useListWindowRestore<T>() {
  const listRef = useRef<FlatList<T> | null>(null);
  const offset = useRef(0);
  const focused = useRef(true);
  const firstFocus = useRef(true);

  const onScroll = useCallback((e: NativeSyntheticEvent<NativeScrollEvent>) => {
    const ne = e.nativeEvent;
    if (!focused.current || !ne.layoutMeasurement?.height) return; // hidden list: stale 0
    offset.current = ne.contentOffset.y;
  }, []);

  useFocusEffect(useCallback(() => {
    focused.current = true;
    if (firstFocus.current) {
      firstFocus.current = false;
      return () => { focused.current = false; };
    }
    const replay = () => {
      const list = listRef.current;
      if (!list) return;
      if (Platform.OS === "web") {
        // Same-offset scrolling fires nothing on web; replay the event at
        // the element's real position instead.
        const node: any = (list as any).getScrollableNode?.();
        if (node && node.scrollTop > 0) node.dispatchEvent(new Event("scroll"));
      } else {
        const y = offset.current;
        if (y <= 0) return;
        // 1 px there and back in one frame: invisible, but it fires onScroll.
        list.scrollToOffset({ offset: y + 1, animated: false });
        list.scrollToOffset({ offset: y, animated: false });
      }
    };
    const raf = requestAnimationFrame(replay);
    const later = setTimeout(replay, SECOND_REPLAY_MS);
    return () => {
      focused.current = false;
      cancelAnimationFrame(raf);
      clearTimeout(later);
    };
  }, []));

  return { listRef, onScroll };
}
