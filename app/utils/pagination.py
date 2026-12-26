

def paginate_queryset(qs, page_num: int, page_size: int):
    total      = qs.count()
    total_page = max(1, (total + page_size - 1) // page_size)
    offset     = (page_num - 1) * page_size
    return {
        "result":      list(qs[offset:offset + page_size]),
        "total":       total,
        "totalPage":   total_page,
        "currentPage": page_num,
    }


MAX_PAGE_SIZE = 100


async def apaginate_queryset(qs, page_num: int, page_size: int, max_page_size: int = MAX_PAGE_SIZE):
    """Version async de paginate_queryset, pour les services async (pas de requête ORM synchrone)."""
    page_num   = max(1, page_num or 1)
    page_size  = min(max(1, page_size or 1), max_page_size)
    total      = await qs.acount()
    total_page = max(1, (total + page_size - 1) // page_size)
    offset     = (page_num - 1) * page_size
    return {
        "result":      [obj async for obj in qs[offset:offset + page_size]],
        "total":       total,
        "totalPage":   total_page,
        "currentPage": page_num,
    }
