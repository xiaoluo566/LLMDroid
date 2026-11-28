"""The ranked FunctionList shown to both LLMDroid Guidance and MAESTRO."""


def guidance_overview(ranked_clusters):
    overview = {}
    for cluster in ranked_clusters:
        if cluster.has_untested_function():
            cluster.write_overview_top5_tojson(overview)
    if not overview:
        for cluster in ranked_clusters:
            cluster.write_overview_top5_tojson(overview, ignore_importance=True)
    return overview


def maestro_cluster_order(utg_clusters, ranked_clusters=None):
    """Put ranked clusters first, then append remaining analyzed clusters without duplicates."""
    ordered, seen = [], set()
    for group in (ranked_clusters or (), utg_clusters or ()):
        for cluster in group:
            key = cluster.get_id()
            if key not in seen:
                seen.add(key)
                ordered.append(cluster)
    return tuple(ordered)


def cluster_function_names(cluster, *, ignore_importance=False):
    """Read a cluster's full untested Function List when available, falling back to Top5."""
    has_untested = cluster.has_untested_function()
    if not has_untested and not ignore_importance:
        return ()
    if callable(getattr(cluster, 'to_json', None)):
        data = cluster.to_json(reanalysis=False)
        functions = data.get('Function List') if isinstance(data, dict) else None
        if isinstance(functions, dict):
            ordered = sorted(functions.items(), key=lambda item: item[1], reverse=True)
            return tuple(name for name, score in ordered if ignore_importance or score > 0)
    overview = {}
    cluster.write_overview_top5_tojson(overview, ignore_importance=ignore_importance)
    entry = overview.get(f'State{cluster.get_id()}', {})
    return tuple(entry.get('FunctionList', ()))
