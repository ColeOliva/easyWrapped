import requests
from bs4 import BeautifulSoup


def print_grid(url):
  html = requests.get(url).content.decode("utf-8")
  soup = BeautifulSoup(html, "html.parser")
  cells = {}
  for row in soup.find("table").find_all("tr")[1:]: # skipping header
    x, ch, y = [td.get_text(strip=True) for td in row.find_all("td")]
    cells[(int(x), int(y))] = ch

  max_x = max(x for x, _ in cells)
  max_y = max(y for _, y in cells)

  # y increases upward, so print from top down
  for y in range(max_y, -1, -1):
    print("".join(cells.get((x, y), " ") for x in range(max_x + 1)))


print(print_grid("https://docs.google.com/document/d/e/2PACX-1vSvM5gDlNvt7npYHhp_XfsJvuntUhq184By5xO_pA4b_gCWeXb6dM6ZxwN8rE6S4ghUsCj2VKR21oEP/pub"))